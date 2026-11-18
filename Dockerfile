# PDF to ECG - container image.
# Build:  docker build -t pdf-to-ecg .
# Run:    docker run --rm --network none -v "<data folder>:/data" pdf-to-ecg /data/report.pdf /data/results
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app

# Pinned libraries first, so this layer is cached when only the code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ecg_extract ./ecg_extract
COPY scripts ./scripts
COPY raster_ecg ./raster_ecg

# The self-tests use synthetic data only; a build that fails them is not produced. Their matplotlib cache is
# removed so that whichever user runs the container (see --user) can create its own.
RUN python -W ignore -m raster_ecg.tests.test_geometry \
 && python -W ignore -m raster_ecg.tests.test_trace \
 && python -W ignore -m ecg_extract.tests.test_detect \
 && rm -rf /tmp/matplotlib

# Run as an unprivileged user. No patient data, scan or result is ever copied into the image:
# input and output folders are mounted at run time.
RUN useradd --create-home --uid 10001 ecg
USER ecg
WORKDIR /data

ENTRYPOINT ["python", "-W", "ignore", "-m", "ecg_extract"]
CMD ["--help"]