"""Assemble context from one project and its active question group."""
from __future__ import annotations

def pack_context(store, *, project, question_group, budget=8, summary_max_chars=900):
    project_id = project["id"]
    group_id = question_group["id"]
    if question_group.get("project_id") != project_id:
        raise ValueError("Question group belongs to a different project")
    lines = [f"Active project: {project.get('name')}", f"Active group: {group_id}"]
    recent = store.turns_for_group(group_id, limit=max(0, budget))
    for turn in reversed(recent):
        if turn.get("status") not in {"success", "uncertain"}:
            continue
        if turn.get("user_text"):
            lines.append("Previous user message: " + str(turn["user_text"])[:2000])
        if turn.get("answer"):
            lines.append("Previous model response: " + str(turn["answer"])[:2000])
    summary = (project.get("summary") or "")[:summary_max_chars]
    if summary:
        lines.append("Project summary: " + summary)
    digests = store.prior_group_digests(project_id, group_id, limit=min(8, max(0, budget)))
    if digests:
        lines.append("Earlier question groups:")
        lines.extend("- " + digest[:160] for digest in digests)
    return "\n".join(lines)
