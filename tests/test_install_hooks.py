"""Офлайн-проверка pre-commit в отдельном временном репозитории, без коммитов."""

import os
import shlex
import shutil
import subprocess
import sys

import pytest

from app.settings import REPO_ROOT

INSTALLER = REPO_ROOT / "scripts/install-hooks.sh"
BASELINE = REPO_ROOT / ".secrets.baseline"
SAMPLE = "--sample file.txt"


@pytest.fixture
def hook_repo(tmp_path):
    bash, git, cat, chmod = (shutil.which(cmd) for cmd in ("bash", "git", "cat", "chmod"))
    if not sys.platform.startswith("linux") or not all((bash, git, cat, chmod)):
        pytest.skip("Нужны Linux, Bash и Git")
    if not (INSTALLER.is_file() and BASELINE.is_file()):
        pytest.skip("Нужны Linux, Bash, Git и скрипт установки хука")
    pytest.importorskip("detect_secrets")

    repo = tmp_path / "repo"
    repo.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "bash").symlink_to(bash)
    (bin_dir / "git").symlink_to(git)
    (bin_dir / "cat").symlink_to(cat)
    (bin_dir / "chmod").symlink_to(chmod)
    python = bin_dir / "python3"
    python.write_text(f'#!{bash}\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON"))}
    env.update(PATH=str(bin_dir), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def run(*args, check=True):
        return subprocess.run(args, cwd=repo, env=env, check=check, capture_output=True, text=True, timeout=15)

    run(git, "init", "-q")
    shutil.copyfile(BASELINE, repo / BASELINE.name)
    run(bash, str(INSTALLER))
    venv_bin = repo / ".venv/bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").symlink_to(tmp_path / "missing-python")
    launcher = venv_bin / "detect-secrets-hook"
    launcher.write_text(f"#!{venv_bin / 'python'}\n", encoding="utf-8")
    launcher.chmod(0o755)
    sample = repo / SAMPLE
    sample.write_text("Обычный текст\n", encoding="utf-8")
    run(git, "add", "--", BASELINE.name, SAMPLE)
    return sample, launcher, bin_dir, git, run


def test_hook_falls_back_to_working_python_and_checks_for_secrets(hook_repo):
    sample, launcher, _, git, run = hook_repo
    with pytest.raises(FileNotFoundError):
        run(str(launcher))  # Файл есть и исполняемый, но Python из shebang отсутствует.

    # Сам исходник теста не должен вызывать ложное срабатывание.
    source = sample.parent / "tests/test_install_hooks.py"
    source.parent.mkdir()
    shutil.copyfile(__file__, source)
    run(git, "add", "--", "tests/test_install_hooks.py")
    run(git, "hook", "run", "pre-commit")

    # Собираем только заголовок во время выполнения, без содержимого ключа.
    header = " ".join(("BEGIN", "RSA", "PRIVATE", "KEY"))
    border = "-" * 5
    sample.write_text(f"{border}{header}{border}\n", encoding="utf-8")
    run(git, "add", "--", SAMPLE)
    result = run(git, "hook", "run", "pre-commit", check=False)
    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert "Private Key" in output and SAMPLE in output


def test_hook_blocks_when_no_scanner_is_available(hook_repo):
    _, _, bin_dir, git, run = hook_repo
    (bin_dir / "python3").unlink()
    result = run(git, "hook", "run", "pre-commit", check=False)
    assert result.returncode == 1 and "detect-secrets не запускается" in result.stderr


def test_hook_rejects_mismatched_worktree_file(hook_repo):
    sample, _, _, git, run = hook_repo
    sample.write_text("Текст после добавления в индекс\n", encoding="utf-8")
    result = run(git, "hook", "run", "pre-commit", check=False)
    assert result.returncode == 1 and "изменения вне индекса" in result.stderr
