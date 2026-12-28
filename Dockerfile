FROM --platform=$BUILDPLATFORM node:24-slim AS screen
WORKDIR /src
COPY review-ui/package.json review-ui/package-lock.json ./
RUN npm ci
COPY review-ui .
RUN npm run check && npm run build

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/venv
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-default-groups --extra feast --extra agents --no-install-project
COPY capsule capsule
RUN uv sync --locked --no-default-groups --extra feast --extra agents --no-editable

FROM python:3.12-slim
RUN useradd --system --uid 10001 capsule && install -d -o 10001 /keys
COPY --from=build /venv /venv
WORKDIR /app
COPY contexts contexts
COPY generated generated
COPY policies policies
COPY samples samples
COPY --from=screen /src/dist review-ui/dist
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1
USER 10001
EXPOSE 8000 9100
ENTRYPOINT ["capsule"]
CMD ["serve", "--host", "0.0.0.0"]
