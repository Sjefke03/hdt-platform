# All platform services in one image; docker-compose.rust.yml starts one binary per container.
# Build context: code/ (the services compile in shared/registry.yaml).
FROM rust:1-slim-bookworm AS build
WORKDIR /src/rust
COPY shared/registry.yaml /src/shared/registry.yaml
COPY rust /src/rust
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/rust/target \
    cargo build --release --locked \
    && find target/release -maxdepth 1 -type f -executable -exec install -Dt /out {} +

FROM debian:bookworm-slim
COPY --from=build /out/ /usr/local/bin/
