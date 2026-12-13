FROM python:3.13-slim
WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY app.py .
USER 10001:10001
RUN python -B -c "import app"
CMD ["python", "-B", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8001"]
