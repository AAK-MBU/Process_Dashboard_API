FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir "fastapi==0.118.0" "uvicorn==0.37.0" \
    && useradd -m -u 1001 mock && mkdir -p /data && chown mock /data
WORKDIR /srv
COPY forms.py app.py ./
COPY sprog_plus ./sprog_plus
USER mock
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
