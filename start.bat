@echo off
if not exist ".venv\Scripts\uvicorn.exe" (
    echo Virtual environment not found. Run:
    echo   python -m venv .venv
    echo   .venv\Scripts\activate
    echo   pip install -r requirements.txt
    pause
    exit /b 1
)
echo Starting SceneFinder on http://127.0.0.1:8000 ...
".venv\Scripts\uvicorn.exe" app.main:app --host 127.0.0.1 --port 8000 --reload
