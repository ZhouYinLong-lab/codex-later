"""Project assignment for locally visible Codex conversations."""

import json
import os
from pathlib import Path, PureWindowsPath


def desktop_state():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        state = json.loads((home / ".codex-global-state.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return as_dict(state)


def as_dict(value):
    return value if isinstance(value, dict) else {}


def project_roots(paths):
    return frozenset(PureWindowsPath(path) for path in paths if isinstance(path, str) and path)


def compile_projects(projects, state):
    names = {project["id"]: project["name"] for project in projects}
    canonical_ids = tuple(names)
    roots = {project["id"]: project_roots(root.get("path") for root in project.get("roots", []))
             for project in projects}
    migrations = as_dict(state.get("app-server-project-id-by-legacy-project-id-by-host"))
    migrated_ids = {}
    for host in migrations.values():
        for old_id, project_id in as_dict(host).items():
            if isinstance(project_id, str) and project_id in names:
                migrated_ids.setdefault(old_id, set()).add(project_id)
    aliases = {old_id: next(iter(targets)) for old_id, targets in migrated_ids.items() if len(targets) == 1}

    legacy_projects = as_dict(state.get("local-projects"))
    for key, project in legacy_projects.items():
        project = as_dict(project)
        local_id = project.get("id") or key
        name = project.get("name")
        if not isinstance(local_id, str) or not isinstance(name, str) or not name:
            continue
        paths = project_roots(project.get("rootPaths") or [])
        candidates = migrated_ids.get(local_id) or {
            project_id for project_id in canonical_ids if names[project_id] == name and roots[project_id] == paths
        }
        if len(candidates) == 1:
            project_id = next(iter(candidates))
        else:
            project_id = f"legacy:{local_id}"
            names[project_id] = name
            roots[project_id] = paths
        aliases[key] = aliases[local_id] = project_id
    return names, roots, aliases


def find_project(cwd, roots):
    if not cwd:
        return None
    directory = PureWindowsPath(cwd)
    candidates = [(len(root.parts), project_id) for project_id, paths in roots.items()
                  for root in paths if root.is_absolute() and directory.is_relative_to(root)]
    if not candidates:
        return None
    depth = max(length for length, _ in candidates)
    matches = {project_id for length, project_id in candidates if length == depth}
    return next(iter(matches)) if len(matches) == 1 else None


def group_chats(threads, projects, state):
    names, roots, aliases = compile_projects(projects, state)
    assignments = as_dict(state.get("thread-project-assignments"))
    standalone = {thread_id for thread_id in state.get("projectless-thread-ids") or [] if isinstance(thread_id, str)}
    grouped = {}
    for thread in threads:
        thread_id = thread["id"]
        project_id = thread.get("projectId")
        if not project_id and thread_id not in standalone:
            assignment = as_dict(assignments.get(thread_id))
            target = assignment.get("projectId")
            if assignment.get("projectKind") == "local" and isinstance(target, str):
                project_id = aliases.get(target, target if target in names else None)
            if not project_id:
                project_id = find_project(thread.get("cwd"), roots)
        if project_id and project_id not in names:
            names[project_id] = f"项目 {project_id[-8:]}"
        grouped[thread_id] = dict(thread, project_id=project_id)
    used_projects = {thread["project_id"] for thread in grouped.values()}
    return {project_id: name for project_id, name in names.items() if project_id in used_projects}, grouped
