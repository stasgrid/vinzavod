# Working conventions

Build the user-approved local AI/ML developer platform described in docs/superpowers/specs/2026-11-15-ai-ml-platform.md.
Keep modules focused. Use meaningful tests through public HTTP/CLI interfaces; follow red/green for application behavior. Mock only external systems, and prove the complete deployed paths against real PostgreSQL, Ollama and MLflow.
No credentials, recovery material, generated private manifests, user documents or model artifacts in git, logs or frontend sources. Keep host access on the existing local gateway. No external paid APIs or host Docker socket mounts.
Work only on assigned files; other agents share this directory. Stage named files, never `git add .`. Keep commits local. Document real limitations; do not display invented metrics or simulate successful training/inference.
