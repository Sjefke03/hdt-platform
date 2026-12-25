# Debian (glibc) base, not Alpine: libroadrunner ships manylinux_2_28 wheels only,
# which cannot be installed against musl, and building roadrunner from source means
# LLVM + CMake in the image. libstdc++6 is the one shared library the wheel needs
# beyond libc.
FROM python:3.11-slim
WORKDIR /app
RUN apt-get update \
 && apt-get install -y --no-install-recommends libstdc++6 \
 && rm -rf /var/lib/apt/lists/*
COPY executable_runners/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shared /app/shared
COPY executable_runners /app/executable_runners
ENV PYTHONPATH=/app
# Compiled-model cache capacity (per runner process). Eight models of the size the
# platform runs is a few hundred MB of JIT-compiled code at most.
ENV SBML_CACHE_SIZE=8
CMD ["python", "-m", "executable_runners.service"]
