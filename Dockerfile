FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
COPY migrations ./migrations

RUN pip install --no-cache-dir -e .

EXPOSE 7861

CMD ["python", "-m", "voice_ai_agent.bank.app"]
