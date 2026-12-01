"""旅游 RAG 后端入口。

启动：
    uvicorn main:app --host 0.0.0.0 --port 8000
    .venv\Scripts\activate
    python -m uvicorn main:app --host 0.0.0.0 --port 8000
"""

from api.import_router import create_app

app = create_app()
