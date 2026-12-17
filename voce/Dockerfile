# «voce»: Italian TTS (Kokoro-82M, voice if_sara) + synthesised jingles + ffmpeg mix -> MP3 episodes.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg for resampling/loudnorm/MP3; espeak-ng as system fallback (kokoro-onnx bundles its own via espeakng-loader).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg espeak-ng curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Model files (Apache-2.0), pinned release + sha256.
ARG KOKORO_URL=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
RUN mkdir -p /models \
 && curl -fsSL -o /models/kokoro-v1.0.onnx "$KOKORO_URL/kokoro-v1.0.onnx" \
 && curl -fsSL -o /models/voices-v1.0.bin "$KOKORO_URL/voices-v1.0.bin" \
 && echo "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5  /models/kokoro-v1.0.onnx" | sha256sum -c - \
 && echo "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d  /models/voices-v1.0.bin" | sha256sum -c -

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements.txt -r requirements-dev.txt

# GPU variant (docker-compose.gpu.yml, VARIANTE=gpu): onnxruntime-gpu (CUDA 13, Blackwell sm_120) with the CUDA/cuDNN
# libraries from the nvidia-* wheels replaces the CPU onnxruntime; with no usable GPU it still runs on the CPU.
# Default (cpu): this step does nothing and the image is the same as before.
# VoxCPM2 variant (docker-compose.voxcpm.yml, VARIANTE=voxcpm, E16 «voce B»): torch (CUDA 13.2) + voxcpm next to
# the CPU Kokoro, which stays the fallback; the model's weights come from the mounted Hugging Face cache at runtime.
ARG VARIANTE=cpu
RUN --mount=type=bind,source=requirements-gpu.txt,target=/tmp/requirements-gpu.txt \
    --mount=type=bind,source=requirements-voxcpm.txt,target=/tmp/requirements-voxcpm.txt \
    if [ "$VARIANTE" = "gpu" ]; then \
      pip uninstall -y onnxruntime && pip install -r /tmp/requirements-gpu.txt \
      && python -c "import onnxruntime as o; assert 'CUDAExecutionProvider' in o.get_available_providers(), o.get_available_providers()"; \
    elif [ "$VARIANTE" = "voxcpm" ]; then \
      pip install -r /tmp/requirements-voxcpm.txt && python -c "import voxcpm, torch; print(torch.version.cuda)"; \
    elif [ "$VARIANTE" != "cpu" ]; then echo "VARIANTE must be cpu, gpu or voxcpm, not $VARIANTE" >&2; exit 1; fi

# VARIANTE=voxcpm: Triton (torch.compile) builds a small C module when the model loads: without a C compiler every
# episode was a 500 («Failed to find C compiler», prova vera 17/12). Python.h is already in the base image.
RUN if [ "$VARIANTE" = "voxcpm" ]; then \
      apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/* \
      && gcc --version | head -1; \
    fi

COPY app ./app
COPY tests ./tests
# the reference voice of «voce B» (VOCE_VOXCPM_RIFERIMENTO in docker-compose.voxcpm.yml): synthetic, designed by VoxCPM2
# on 15/12 from the voice description (~/voce-prove-1512/out/vox_pulita_ref.wav, sample 06_c), never a real person
COPY riferimenti ./riferimenti
COPY pytest.ini ./

RUN useradd --system --uid 10095 --home /app voce
# The caches (docker-compose.voxcpm.yml mounts the volume voce_cache here: torch.compile, Triton, numba), writable by the
# service's user. HOME is /app (root's): Triton and numba must not write there or in site-packages (500, 17/12). A new
# named volume gets these folders, with their owner, from the image on its first mount.
# The folders exist in every variant (empty, a few bytes): the ENV below holds also without the compose file.
RUN mkdir -p /cache/inductor /cache/triton /cache/numba && chown -R voce /cache
ENV NUMBA_CACHE_DIR=/cache/numba TRITON_CACHE_DIR=/cache/triton
USER voce

ENV VOCE_MODELLO=/models/kokoro-v1.0.onnx VOCE_VOCI=/models/voices-v1.0.bin VOCE_THREADS=8
EXPOSE 8095
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8095/salute', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8095", "--workers", "1"]
