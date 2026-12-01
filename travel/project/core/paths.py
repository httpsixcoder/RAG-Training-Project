"""项目路径常量（全部基于本文件位置推导，避免硬编码盘符）。"""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMP_ROOT = PROJECT_ROOT / "temp-files"
UPLOAD_DIR = TEMP_ROOT / "uploads"
WORK_DIR = TEMP_ROOT / "import_work"
LOG_DIR = PROJECT_ROOT / "logs"
FRONT_DIR = PROJECT_ROOT / "front"
EVAL_ARTIFACT_DIR = TEMP_ROOT / "eval-artifacts"


def get_eval_artifact_path(run_id: str, filename: str) -> Path:
    """评估产物路径：eval-artifacts/{run_id}/{filename}。"""
    return EVAL_ARTIFACT_DIR / str(run_id) / filename


for _directory in (TEMP_ROOT, UPLOAD_DIR, WORK_DIR, LOG_DIR, EVAL_ARTIFACT_DIR):
    _directory.mkdir(parents=True, exist_ok=True)
