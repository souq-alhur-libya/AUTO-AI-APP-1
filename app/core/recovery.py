"""Read-only project recovery diagnostics and conservative next-step advice."""
from __future__ import annotations


def _strongly_connected_components(node_ids: set[str], edges: list[tuple[str, str]]) -> list[list[str]]:
    """Iterative Kosaraju pass; safe for large projects without recursion depth risk."""
    graph = {node: [] for node in node_ids}
    reverse = {node: [] for node in node_ids}
    self_loops = {source for source, target in edges if source == target and source in graph}
    for source, target in edges:
        if source in graph and target in graph:
            graph[source].append(target)
            reverse[target].append(source)

    visited: set[str] = set()
    finish_order: list[str] = []
    for root in graph:
        if root in visited:
            continue
        stack = [(root, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                finish_order.append(node)
                continue
            if node in visited:
                continue
            visited.add(node)
            stack.append((node, True))
            for neighbor in graph[node]:
                if neighbor not in visited:
                    stack.append((neighbor, False))

    assigned: set[str] = set()
    components: list[list[str]] = []
    for root in reversed(finish_order):
        if root in assigned:
            continue
        component = []
        stack = [root]
        assigned.add(root)
        while stack:
            node = stack.pop()
            component.append(node)
            for neighbor in reverse[node]:
                if neighbor not in assigned:
                    assigned.add(neighbor)
                    stack.append(neighbor)
        if len(component) > 1 or (len(component) == 1 and component[0] in self_loops):
            components.append(sorted(component))
    return components


def diagnose_recovery(
    tasks: list[dict], jobs: list[dict], phases: list[dict],
    dependencies: list[dict] | None = None,
) -> dict:
    """Read-only integrity and recovery diagnosis for one project."""
    dependencies = dependencies or []
    task_by_id = {t.get('id'): t for t in tasks}
    task_ids = set(task_by_id)
    findings: list[dict] = []
    for task in tasks:
        if task.get('status') == 'blocked':
            findings.append({'code':'blocked_task','severity':'warning','entity_id':task.get('id'),
                'title':task.get('title',''),'recommendation':'راجع سبب التعطيل والاعتماديات قبل إعادة الجدولة.'})
    for job in jobs:
        status = job.get('status')
        if status == 'failed':
            findings.append({'code':'failed_execution','severity':'high','entity_id':job.get('id'),
                'title':job.get('job_type',''),'recommendation':'راجع آخر خطأ ومحاولات التنفيذ؛ لا تعِد المحاولة قبل التأكد من أن العملية آمنة وقابلة للتكرار.'})
        elif status == 'running':
            findings.append({'code':'possibly_stale_execution','severity':'warning','entity_id':job.get('id'),
                'title':job.get('job_type',''),'recommendation':'تحقق من صلاحية مهلة العامل وحالة العملية قبل أي تدخل.'})
        elif status == 'queued':
            findings.append({'code':'queued_execution','severity':'info','entity_id':job.get('id'),
                'title':job.get('job_type',''),'recommendation':'تحقق من وقت الإتاحة وعدد المحاولات واعتماديات المهمة.'})
        if job.get('task_id') and job.get('task_id') not in task_by_id:
            findings.append({'code':'orphan_task_reference','severity':'high','entity_id':job.get('id'),
                'title':'مرجع مهمة غير موجود','recommendation':'افحص سلامة الربط؛ لا تحذف سجل التنفيذ تلقائياً.'})

    phase_status = {p.get('id'):p.get('status') for p in phases}
    for task in tasks:
        phase_id = task.get('phase_id')
        if phase_id and phase_id not in phase_status:
            findings.append({'code':'missing_phase_reference','severity':'high','entity_id':task.get('id'),
                'title':task.get('title',''),'recommendation':'راجع ارتباط المرحلة قبل تعديل المهمة.'})

    valid_edges: list[tuple[str, str]] = []
    missing_dependency_count = 0
    for dep in dependencies:
        source, target = dep.get('task_id'), dep.get('depends_on_task_id')
        if source not in task_ids or target not in task_ids:
            missing_dependency_count += 1
            findings.append({'code':'orphan_dependency_reference','severity':'high','entity_id':source or target,
                'title':'اعتمادية تشير إلى مهمة غير موجودة','recommendation':'افحص سلامة سجل الاعتمادية دون حذفه تلقائياً.'})
            continue
        valid_edges.append((source, target))
        target_task = task_by_id[target]
        source_task = task_by_id[source]
        if target_task.get('status') != 'completed' and source_task.get('status') in {'in_progress', 'completed'}:
            findings.append({'code':'unfinished_prerequisite','severity':'warning','entity_id':source,
                'title':source_task.get('title',''),'recommendation':'توجد مهمة سابقة غير مكتملة؛ راجع ترتيب التنفيذ قبل اعتبار المهمة متقدمة.'})

    cycles = _strongly_connected_components(task_ids, valid_edges)
    for component in cycles:
        findings.append({'code':'dependency_cycle','severity':'high','entity_id':component[0],
            'title':'دورة اعتماديات بين ' + str(len(component)) + ' مهام',
            'related_task_ids':component,
            'recommendation':'أزل تعارض الاعتماديات يدوياً بعد مراجعة التسلسل الصحيح؛ لن تُعدّل الروابط تلقائياً.'})

    counts = {s:sum(1 for t in tasks if t.get('status') == s) for s in ('pending','in_progress','blocked','completed','cancelled')}
    high = sum(1 for f in findings if f['severity'] == 'high')
    return {'summary':{'task_count':len(tasks),'execution_count':len(jobs),'phase_count':len(phases),
                       'dependency_count':len(dependencies),'dependency_cycle_count':len(cycles),
                       'orphan_dependency_count':missing_dependency_count,
                       'task_status_counts':counts,'finding_count':len(findings),'high_severity_count':high},
            'findings':findings,
            'dependency_cycles':cycles,
            'recommended_next_step':'عالج نتائج الخطورة العالية أولاً، خصوصاً دورات الاعتماديات والمراجع اليتيمة، ثم راجع المهام المحجوبة والتنفيذات المتوقفة.' if high else 'راجع التحذيرات ثم اختر المهمة الجاهزة التالية حسب الأولوية والاعتماديات.',
            'mutations_performed':False,'automatic_retry':False,'automatic_task_updates':False}


SAFE_RETRY_JOB_TYPES = frozenset({"task.update_status", "project.create_checkpoint"})


def assess_retry_readiness(
    job: dict,
    *,
    project_exists: bool,
    task_exists: bool,
) -> dict:
    """Return a conservative retry recommendation; this function never mutates state."""
    job_id = job.get("id")
    job_type = job.get("job_type")
    status = job.get("status")
    attempts = job.get("attempts")
    max_attempts = job.get("max_attempts")
    reasons: list[str] = []

    if job_type not in SAFE_RETRY_JOB_TYPES:
        reasons.append("نوع العملية غير موجود في قائمة إعادة المحاولة المسموح بها.")
    if status != "failed":
        reasons.append("إعادة التقييم متاحة هنا للسجلات ذات الحالة failed فقط.")
    if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 0:
        reasons.append("عداد المحاولات غير صالح.")
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 10:
        reasons.append("الحد الأقصى للمحاولات غير صالح.")
    elif isinstance(attempts, int) and not isinstance(attempts, bool) and attempts >= max_attempts:
        reasons.append("تم استنفاد ميزانية المحاولات.")
    if job.get("lease_until"):
        reasons.append("سجل التنفيذ ما زال يحمل مهلة عامل؛ يجب حسم حالة العامل/المهلة أولاً.")
    if not project_exists:
        reasons.append("المشروع المرتبط غير موجود أو غير متاح ضمن مساحة المستأجر.")
    if job.get("task_id") and not task_exists:
        reasons.append("المهمة المرتبطة غير موجودة ضمن المشروع.")
    if not (job.get("last_error") or "").strip():
        reasons.append("لا يوجد وصف للخطأ الأخير؛ يلزم فحص بشري قبل أي إعادة تنفيذ.")

    eligible = not reasons
    return {
        "job_id": job_id,
        "job_type": job_type,
        "status": status,
        "attempts": attempts,
        "max_attempts": max_attempts,
        "retry_eligible": eligible,
        "decision": "eligible_for_human_approval" if eligible else "human_review_or_no_retry",
        "reasons": reasons,
        "requires_human_approval": True,
        "retry_executed": False,
        "mutations_performed": False,
    }
