# CPU-only Ollama with the demo model baked in, for the k3s demo (docs/kubernetes.md).
# The upstream image carries the GPU runtimes (CUDA, ROCm, Vulkan): most of its size, and
# unused here. The model is pulled at build time so a scaled-out pod starts without a
# download and the demo needs no network.
# Build context is the repository root:
#   docker build -f deploy/ollama/Dockerfile -t kano-proxy-ollama:<version> .
ARG OLLAMA_VERSION=0.40.21
FROM ollama/ollama:${OLLAMA_VERSION} AS fetch
ARG MODEL=qwen2.5:0.5b
ENV OLLAMA_MODELS=/models
RUN ollama serve >/tmp/serve.log 2>&1 & \
    for i in $(seq 1 60); do ollama list >/dev/null 2>&1 && break; sleep 1; done; \
    ollama pull "${MODEL}" \
 && rm -rf /usr/lib/ollama/cuda* /usr/lib/ollama/rocm* /usr/lib/ollama/vulkan* /usr/lib/ollama/mlx*

FROM ubuntu:24.04
ARG MODEL=qwen2.5:0.5b
COPY --from=fetch /usr/bin/ollama /usr/bin/ollama
COPY --from=fetch /usr/lib/ollama /usr/lib/ollama
COPY --from=fetch /models /models
RUN useradd --system --uid 10001 --create-home ollama
USER ollama
ENV OLLAMA_HOST=0.0.0.0:11434 \
    OLLAMA_MODELS=/models \
    OLLAMA_NOPRUNE=1 \
    OLLAMA_DEMO_MODEL=${MODEL}
EXPOSE 11434
ENTRYPOINT ["/usr/bin/ollama"]
CMD ["serve"]
