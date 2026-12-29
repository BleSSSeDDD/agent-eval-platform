FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt requirements-integrations.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-integrations.txt
COPY agent_eval/ agent_eval/
COPY data/ data/
COPY web/ web/
RUN useradd --system --create-home eval && install -d -o eval /state
ENV EVAL_SQLITE=/state/runs.sqlite3 PYTHONDONTWRITEBYTECODE=1
USER eval
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "agent_eval.api:app", "--host", "0.0.0.0", "--port", "8000"]
