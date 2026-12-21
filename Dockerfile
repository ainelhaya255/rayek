FROM python:3.12-slim

# Rayek — deploy-ready for HuggingFace Spaces (Docker SDK) and Render.
# HF Spaces: README metadata sets app_port 8080; container listens on $PORT.
# Render: injects $PORT automatically; this CMD respects it.

# HF Spaces runs containers as uid 1000.
RUN useradd -m -u 1000 rayek
USER rayek
ENV HOME=/home/rayek \
    PATH=/home/rayek/.local/bin:$PATH
WORKDIR $HOME/app

COPY --chown=rayek requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=rayek app/ ./app/
COPY --chown=rayek static/ ./static/
COPY --chown=rayek scripts/ ./scripts/
RUN mkdir -p data workspace \
    && (python3 scripts/generate_icons.py || true)

ENV PORT=8080 \
    RAYEK_ALLOW_SHELL=false
EXPOSE 8080 7860
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
