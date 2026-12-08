ARG PYTHON_BASE=python:3.12-slim-bookworm
FROM ${PYTHON_BASE} AS wheels
WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
ARG OFFLINE_BUILD=0
RUN if [ "$OFFLINE_BUILD" = 1 ]; then \
      python -m pip wheel --no-index --no-deps --no-build-isolation --no-cache-dir --wheel-dir /wheels .; \
    else \
      python -m pip wheel --no-cache-dir --wheel-dir /wheels .; \
    fi

FROM ${PYTHON_BASE}
RUN --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    python -m pip install --no-index --no-cache-dir --find-links=/wheels /wheels/miaproc-*.whl
ENTRYPOINT ["miaproc"]
CMD ["--help"]
