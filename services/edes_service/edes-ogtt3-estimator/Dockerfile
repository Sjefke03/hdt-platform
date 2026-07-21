FROM julia:1.12
WORKDIR /app
RUN julia --project=/app -e " \
        import Pkg; \
        Pkg.add([\"Optim\", \"OrdinaryDiffEqTsit5\", \"JSON\"]); \
        Pkg.precompile()" && \
    rm -rf /root/.julia/registries \
           /root/.julia/clones \
           /root/.julia/logs && \
    find /root/.julia -name "*.o" -delete && \
    find /root/.julia -name "*.a" -delete
COPY src/ /app/src/
COPY edes_universal_runner.jl /app/
COPY ontology/ /app/ontology/
ENV EDES_AUTO_PKG=0
ENV EDES_INPUT_DIR=/data
ENV EDES_OUTPUT_DIR=/data
ENTRYPOINT ["julia", "/app/edes_universal_runner.jl", "-scenario", "ogtt3", "-mode", "estimate"]
