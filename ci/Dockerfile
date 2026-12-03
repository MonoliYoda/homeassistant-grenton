# CI image: ruff plus the Home Assistant test stack, pinned to the Home
# Assistant release running in production. Built and run on Hades by
# scripts/ci.sh; the working tree is mounted read-only at /src.
#
# pytest-homeassistant-custom-component 0.13.373 pins homeassistant==2026.10.2.
# Bump both together when production moves to a new Home Assistant release.
FROM python:3.14-slim

LABEL org.grenton.ci="1"

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    RUFF_NO_CACHE=true \
    GRENTON_CI=1

RUN pip install \
        "pytest-homeassistant-custom-component==0.13.373" \
        "ruff==0.17.6"

WORKDIR /src
