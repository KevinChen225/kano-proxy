# The kano-proxy CLI as an image, for the k3s tunnel pod (docs/kubernetes.md).
# Build context is the repository root:
#   docker build -f deploy/cli/Dockerfile -t kano-proxy-cli:<version> .
FROM rust:1-bookworm AS build
WORKDIR /src
COPY apps/cli ./apps/cli
WORKDIR /src/apps/cli
RUN --mount=type=cache,id=cargo-registry,target=/usr/local/cargo/registry \
    --mount=type=cache,id=kano-proxy-cli-target,target=/src/apps/cli/target \
    cargo build --release --locked \
 && cp target/release/kano-proxy /usr/local/bin/kano-proxy

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --create-home kano
COPY --from=build /usr/local/bin/kano-proxy /usr/local/bin/kano-proxy
USER kano
ENTRYPOINT ["/usr/local/bin/kano-proxy"]
