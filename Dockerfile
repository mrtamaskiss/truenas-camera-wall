FROM debian:trixie-slim

# Debian's free iHD build lacks VideoProc and full-power H.264 encode on older
# Intel GPUs (e.g. Kaby Lake HD 630); the non-free build provides both.
# Trixie's FFmpeg 7.1 can crop VAAPI frames without copying them to the CPU.
RUN sed -i 's/^Components: main$/Components: main non-free non-free-firmware/' \
        /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        fonts-dejavu-core \
        intel-gpu-tools \
        intel-media-va-driver-non-free \
        libva-drm2 \
        python3 \
        python3-yaml \
        tini \
        vainfo \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY src/ /app/src/

ENV CAMERA_WALL_CONFIG=/config/config.yaml \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

EXPOSE 8088

ENTRYPOINT ["/usr/bin/tini", "--", "python3", "-m", "camera_wall"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python3", "-m", "camera_wall.healthcheck"]
