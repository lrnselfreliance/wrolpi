# The WROLPi Worker: Whisper transcription for this and other WROLPi (worker/).
#
# Debian 12, not 13: the legacy stack's CTranslate2 3 asks for an executable stack, which Debian 13's glibc refuses to
# load.  Python 3.12: the newest that CTranslate2 3 has a wheel for.
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1
# pip's cache would double the image: NVIDIA's libraries are gigabytes.
ENV PIP_NO_CACHE_DIR=1
WORKDIR /opt/wrolpi

RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*

COPY scripts/install_python_requirements.sh /opt/install_python_requirements.sh

# Two stacks of CTranslate2 and NVIDIA's libraries, each in its own virtual environment; the Worker uses the one that
# can use its GPU (worker/hardware.py).  The service itself runs in the current stack.
COPY docker/worker/requirements.txt docker/worker/requirements.lock /opt/worker/requirements/current/
RUN python -m venv /opt/worker/current \
    && /opt/install_python_requirements.sh /opt/worker/current/bin/pip /opt/worker/requirements/current/requirements.txt

# NVIDIA publishes its CUDA 11 libraries for x86_64 only; elsewhere the legacy stack is left out, and the Worker
# finds it cannot be used.
#
# PIP_NO_DEPS: faster-whisper 0.10.1 declares PyAV 10, and the lock replaces it (legacy/overrides.txt), which pip
# would refuse.  The lock is complete, so pip has no dependencies to add.
COPY docker/worker/legacy/requirements.txt docker/worker/legacy/requirements.lock /opt/worker/requirements/legacy/
RUN if [ "$(uname -m)" = "x86_64" ]; then \
      python -m venv /opt/worker/legacy \
      && PIP_NO_DEPS=1 /opt/install_python_requirements.sh /opt/worker/legacy/bin/pip /opt/worker/requirements/legacy/requirements.txt; \
    fi

# The tiny model, which a stack must transcribe with before the Worker uses it (worker.hardware.self_test).
RUN MODEL_URL="https://huggingface.co/Systran/faster-whisper-tiny/resolve/d90ca5fe260221311c53c58e660288d3deb8d356" \
    && mkdir -p /opt/worker/self-test-model && cd /opt/worker/self-test-model \
    && for file in config.json model.bin tokenizer.json vocabulary.txt; do \
         curl -fsSL --retry 3 "${MODEL_URL}/${file}" -o "${file}" || exit 1; \
       done \
    # Assert the hashes to avoid malicious or invalid files.
    && echo "a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8  config.json" | sha256sum -c - \
    && echo "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1  model.bin" | sha256sum -c - \
    && echo "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab  tokenizer.json" | sha256sum -c - \
    && echo "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913  vocabulary.txt" | sha256sum -c -

COPY worker /opt/wrolpi/worker

# Downloaded models are kept in a volume.  A new volume takes this directory's mode: any user may write, because
# docker-compose.yml runs the Worker as the user that owns the media directory.
RUN useradd --create-home --uid 1000 wrolpi && mkdir /models && chmod 777 /models
USER wrolpi
VOLUME /models
# Hugging Face's own files (not the models), for a user with no home.
ENV HF_HOME=/models/.huggingface

ENTRYPOINT [ "/opt/worker/current/bin/python", "-m", "worker", "--host", "0.0.0.0", "--port", "8080" ]
