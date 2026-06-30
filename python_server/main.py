# Production entry point: re-export the FastAPI app from backend.
# Service and run_production.sh use: uvicorn python_server.main:app
from backend.main import app  # noqa: F401
