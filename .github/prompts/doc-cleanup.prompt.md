---
description: "Audit and consolidate PyMD project documentation."
argument-hint: "optional: specific files or categories to focus on"
agent: "agent"
tools: [file_search, grep_search, read_file, list_dir]
---

Audit and consolidate the Markdown documentation in this PyMD workspace.

## Steps

1. **Inventory** tracked project documentation. Do not treat files under
   `data/` or `Output/`, or untracked user files, as project guides.

2. Use the canonical documentation set:
   - `README.md` and `README_en.md`: product overview and quick start
   - `DEPLOYMENT.md`: deployment modes and their limits
   - `DEVELOPMENT.md`: architecture, validation, and contributor guidance
   - Keep samples and tool-specific documentation with their content.

3. Check all affected references, including packaging scripts and deployment
   templates.

4. Consolidate duplicate guides and remove stale project documentation only
   when the user has authorized cleanup. Preserve personal files and unrelated
   worktree changes.

5. Validate links and report the remaining canonical documents.

{{args}}
