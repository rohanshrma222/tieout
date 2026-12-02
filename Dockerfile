# Single `docker run` reproduction of the pipeline.
#
# The corpus PDFs are not baked into the image - they are public documents
# fetched at run time by scripts/fetch.py and verified against the checksums in
# corpus/sources.csv. Mount a volume at /work to keep the raster cache between
# runs, otherwise every run re-rasterises.

FROM python:3.11-slim-bookworm

# tesseract is here for pipeline stage 4's OCR fallback on the scanned
# document. It is the only system dependency: pymupdf ships its own rasteriser.
RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        tesseract-ocr \
        tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /usr/local/bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    TIEOUT_WORK_DIR=/work \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so a code change does not invalidate the dependency layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --all-extras

COPY src/ ./src/
COPY scripts/ ./scripts/
COPY evals/ ./evals/
COPY corpus/sources.csv ./corpus/sources.csv
RUN uv sync --frozen --all-extras

VOLUME ["/work", "/app/corpus/pdf"]

# ANTHROPIC_API_KEY is passed in at run time (docker run -e ANTHROPIC_API_KEY),
# never built in. There is no secret in this image.
ENTRYPOINT ["uv", "run", "python", "-m", "tieout"]
CMD ["--help"]
