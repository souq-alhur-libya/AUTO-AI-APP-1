"""Durable, allow-listed local job worker. Never executes arbitrary shell/code."""
from __future__ import annotations
import json, logging, threading, uuid
from time import monotonic
from datetime import datetime, timedelta, timezone
from pathlib import Path
from app.database.db import connect, transaction
log = logging.getLogger(__name__)
def _utc_after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
class JobWorker:
    def __init__(self, db_path: Path, tenant_id: str, poll_seconds: float = 0.75):
        self.db_path, self.tenant_id, self.poll_seconds = db_path, tenant_id, poll_seconds
        self._stop = threading.Event(); self._thread = None
        self._started_at = None; self._stopped_at = None
        self._last_error_type = None; self._stop_timed_out = False
    def start(self):
        if self._thread and self._thread.is_alive(): return False
        self._stop.clear(); self._stop_timed_out = False
        self._started_at = datetime.now(timezone.utc).isoformat()
        self._thread = threading.Thread(target=self._run, name='auto-ai-job-worker', daemon=True)
        self._thread.start()
        return True
    def stop(self, timeout: float = 5.0) -> bool:
        """Request cooperative shutdown; True means the worker thread has exited."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=max(0.0, timeout))
        stopped = not self.is_running()
        self._stop_timed_out = not stopped
        if stopped:
            self._stopped_at = datetime.now(timezone.utc).isoformat()
        return stopped
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())
    def status(self) -> dict:
        running = self.is_running()
        return {
            'state': 'running' if running and not self._stop.is_set() else ('stopping' if running else 'stopped'),
            'started_at': self._started_at,
            'stopped_at': self._stopped_at,
            'stop_timed_out': self._stop_timed_out,
            'last_error_type': self._last_error_type,
        }
    def _run(self):
        while not self._stop.is_set():
            try:
                job = self._claim_one()
                if job: self._execute(job)
                else: self._stop.wait(self.poll_seconds)
            except Exception as exc:
                self._last_error_type = type(exc).__name__
                log.exception('Background worker iteration failed')
                self._stop.wait(self.poll_seconds)
    def _claim_one(self):
        with connect(self.db_path) as db, transaction(db):
            now = datetime.now(timezone.utc).isoformat()
            row = db.execute("SELECT * FROM execution_jobs WHERE tenant_id=? AND status='queued' AND attempts < max_attempts AND (available_at IS NULL OR available_at <= ?) ORDER BY created_at LIMIT 1", (self.tenant_id, now)).fetchone()
            # Expired jobs that exhausted their retry budget must not remain stuck in running.
            db.execute("UPDATE execution_attempts SET status='failed',error_text=COALESCE(error_text,'Worker lease expired after retry budget'),finished_at=CURRENT_TIMESTAMP WHERE status='running' AND job_id IN (SELECT id FROM execution_jobs WHERE tenant_id=? AND status='running' AND attempts >= max_attempts AND lease_until IS NOT NULL AND lease_until < ?)", (self.tenant_id, now))
            db.execute("UPDATE execution_jobs SET status='failed',last_error=COALESCE(last_error,'Worker lease expired after retry budget'),worker_id=NULL,lease_until=NULL,updated_at=CURRENT_TIMESTAMP WHERE tenant_id=? AND status='running' AND attempts >= max_attempts AND lease_until IS NOT NULL AND lease_until < ?", (self.tenant_id, now))
            if not row:
                row = db.execute("SELECT * FROM execution_jobs WHERE tenant_id=? AND status='running' AND attempts < max_attempts AND lease_until IS NOT NULL AND lease_until < ? ORDER BY updated_at LIMIT 1", (self.tenant_id, now)).fetchone()
            if not row: return None
            # A reclaimed lease means the previous process may have died mid-handler.
            if row['status'] == 'running' and row['worker_id']:
                db.execute("UPDATE execution_attempts SET status='failed',error_text=COALESCE(error_text,'Worker lease expired; execution outcome may require idempotent replay'),finished_at=CURRENT_TIMESTAMP WHERE job_id=? AND attempt_no=? AND status='running'", (row['id'], row['attempts']))
            attempt_no, worker_id = int(row['attempts']) + 1, str(uuid.uuid4())
            db.execute("UPDATE execution_jobs SET status='running',attempts=?,worker_id=?,lease_until=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (attempt_no, worker_id, _utc_after(90), row['id']))
            db.execute("INSERT INTO execution_attempts(job_id,attempt_no,worker_id,status) VALUES(?,?,?,'running')", (row['id'], attempt_no, worker_id))
            return dict(row) | {'attempt_no':attempt_no,'worker_id':worker_id}
    def _execute(self, job):
        try: result = self._dispatch(job, json.loads(job['payload_json']))
        except Exception as exc: self._finish(job, False, error=f'{type(exc).__name__}: {exc}'); return
        self._finish(job, True, result=result)
    def _dispatch(self, job, payload):
        kind = job['job_type']
        if kind == 'task.update_status':
            status = payload.get('status'); allowed = {'pending','in_progress','blocked','completed','cancelled'}
            if status not in allowed or set(payload) != {'status'} or not job.get('task_id'): raise ValueError('Invalid task status payload or missing task_id')
            with connect(self.db_path) as db, transaction(db):
                cur = db.execute('UPDATE tasks SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND project_id=? AND tenant_id=?', (status,job['task_id'],job['project_id'],self.tenant_id))
                if cur.rowcount != 1: raise ValueError('Task no longer exists in this project')
            return {'task_id':job['task_id'],'status':status}
        if kind == 'project.create_checkpoint':
            if set(payload)-{'label','state'} or not isinstance(payload.get('state'),dict): raise ValueError('Expected object state and optional label')
            label = str(payload.get('label','Checkpoint'))[:120]; state_json = json.dumps(payload['state'],ensure_ascii=False,separators=(',',':'))
            if len(state_json.encode()) > 100_000: raise ValueError('Checkpoint state exceeds 100 KB')
            with connect(self.db_path) as db, transaction(db):
                if not db.execute('SELECT 1 FROM projects WHERE id=? AND tenant_id=?',(job['project_id'],self.tenant_id)).fetchone(): raise ValueError('Project no longer exists')
                existing = db.execute('SELECT id,label FROM execution_checkpoints WHERE job_id=?', (job['id'],)).fetchone()
                if existing:
                    return {'checkpoint_id':existing['id'],'label':existing['label'],'deduplicated':True}
                cid = str(uuid.uuid4())
                db.execute('INSERT INTO execution_checkpoints(id,tenant_id,project_id,job_id,label,state_json) VALUES(?,?,?,?,?,?)',(cid,self.tenant_id,job['project_id'],job['id'],label,state_json))
            return {'checkpoint_id':cid,'label':label,'deduplicated':False}
        raise ValueError(f'Unsupported job_type: {kind}')
    def _finish(self, job, success, result=None, error=None):
        with connect(self.db_path) as db, transaction(db):
            status = 'succeeded' if success else ('queued' if job['attempt_no'] < int(job['max_attempts']) else 'failed')
            delay = min(300, 2 ** int(job['attempt_no'])) if not success and status == 'queued' else 0
            available_at = _utc_after(delay) if status == 'queued' else None
            # Check ownership before touching either record. BEGIN IMMEDIATE prevents a competing claim.
            owner = db.execute("SELECT worker_id,status FROM execution_jobs WHERE id=?", (job['id'],)).fetchone()
            if not owner or owner['worker_id'] != job['worker_id'] or owner['status'] != 'running':
                return False
            attempt = db.execute("UPDATE execution_attempts SET status=?,result_json=?,error_text=?,finished_at=CURRENT_TIMESTAMP WHERE job_id=? AND attempt_no=? AND worker_id=? AND status='running'",('succeeded' if success else 'failed',json.dumps(result,ensure_ascii=False) if result is not None else None,error,job['id'],job['attempt_no'],job['worker_id']))
            if attempt.rowcount != 1:
                raise RuntimeError('Current execution attempt record is missing or no longer running')
            cur = db.execute("UPDATE execution_jobs SET status=?,result_json=?,last_error=?,available_at=?,worker_id=NULL,lease_until=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=? AND worker_id=? AND status='running'",(status,json.dumps(result,ensure_ascii=False) if result is not None else None,error,available_at,job['id'],job['worker_id']))
            if cur.rowcount != 1:
                raise RuntimeError('Execution job ownership changed during finalization')
            db.execute('INSERT INTO audit_events(tenant_id,actor,event_type,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)',(self.tenant_id,'local-worker',f'execution.{status}','execution_job',job['id'],json.dumps({'attempt':job['attempt_no'],'error':error,'requested_by':job.get('requested_by') or 'local-owner','worker_id':job['worker_id']},ensure_ascii=False)))
            return True
