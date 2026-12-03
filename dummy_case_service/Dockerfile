FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
# API_TOKEN is supplied at runtime, never baked into the image.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "9000"]
