FROM python:3.13.5-slim-bookworm

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m pip install --no-cache-dir \
        --index-url https://download.pytorch.org/whl/cpu \
        torch==2.6.0+cpu \
    && python -m pip install --no-cache-dir \
        numpy==2.1.3 \
        diffusers==0.40.0 \
        safetensors \
        Pillow

RUN python -I -c "import diffusers, numpy, PIL, safetensors, torch; print(torch.__version__, diffusers.__version__, numpy.__version__)"
