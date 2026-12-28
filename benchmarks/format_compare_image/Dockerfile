# The matched-pair Docker executable for benchmarks/format_compare.py.
#
# This image is the SAME SCIENCE as the `sbml` format executable it is compared
# against: it carries the same SBML document, binds the same parameters, and
# integrates it with the same libroadrunner build, through the same
# code/executable_runners/sbml_utils.py run path. The only difference is the
# deployment shape — a container per run, so the compiled model dies with the
# process and every run pays the LLVM JIT compile again.
#
# libroadrunner is not pip-installed here: the venv that the `sbml` side uses is
# copied in wholesale, so both sides run bit-identical binaries and the A/B
# cannot be contaminated by a different roadrunner build.
FROM python:3.13-slim

COPY venv /opt/venv
COPY sbml_utils.py /app/sbml_utils.py
COPY entrypoint.py /app/entrypoint.py
COPY model.xml /app/model.xml
COPY spec.json /app/spec.json

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
ENTRYPOINT ["/opt/venv/bin/python", "/app/entrypoint.py"]
