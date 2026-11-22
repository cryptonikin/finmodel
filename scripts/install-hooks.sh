#!/usr/bin/env bash
# Ставит git pre-commit hook: detect-secrets по индексируемым файлам (TASK_F0 §4).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
hook="$(git rev-parse --git-path hooks/pre-commit)"
cat > "$hook" <<'HOOK'
#!/usr/bin/env bash
# finmodel: detect-secrets pre-commit (установлен scripts/install-hooks.sh)
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
cd "$root"

git diff --cached --name-only --no-renames --diff-filter=ACMT -z | (
  files=()
  while IFS= read -r -d '' f; do files+=("$f"); done
  [ "${#files[@]}" -gt 0 ] || exit 0

  # Сканер читает рабочие файлы: не проверять другую версию вместо добавленной в индекс.
  if ! git --literal-pathspecs diff --quiet -- .secrets.baseline "${files[@]}"; then
    echo "ОСТАНОВЛЕНО: не удалось сверить индекс или проверяемые файлы имеют изменения вне индекса." >&2
    exit 1
  fi

  scanner=()
  # Исполняемый файл из старой .venv может ссылаться на отсутствующий Python.
  for py in "$root/.venv/bin/python" "$root/.venv/Scripts/python.exe" \
            "$(command -v python3 || true)" "$(command -v python || true)"; do
    if [ -x "$py" ] && "$py" -m detect_secrets.pre_commit_hook --help >/dev/null 2>&1; then
      scanner=("$py" -m detect_secrets.pre_commit_hook)
      break
    fi
  done
  if [ "${#scanner[@]}" -eq 0 ] && detect-secrets-hook --help >/dev/null 2>&1; then
    scanner=(detect-secrets-hook)
  fi
  if [ "${#scanner[@]}" -eq 0 ]; then
    echo "ОСТАНОВЛЕНО: detect-secrets не запускается. Установите requirements-dev.txt в рабочее окружение Python." >&2
    exit 1
  fi

  if ! "${scanner[@]}" --baseline .secrets.baseline -- "${files[@]}"; then
    echo "ОСТАНОВЛЕНО: проверка detect-secrets не прошла; подробности выше." >&2
    exit 1
  fi
)
HOOK
chmod +x "$hook"
echo "pre-commit hook установлен: $hook"
