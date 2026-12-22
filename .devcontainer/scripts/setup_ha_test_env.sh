#!/usr/bin/env bash
set -euo pipefail

# Minimal devcontainer setup script — assumes the image provides a working, writable venv at /opt/venv
VENV="/opt/venv"
WORKSPACE_DIR="/workspaces/hacs-udi-iox"
PYISYOX_DIR="/workspaces/pyisyox"
WHEEL_DIR="${WORKSPACE_DIR}/.wheels"
PIP_CACHE_DIR="${WORKSPACE_DIR}/.cache/pip"

if [ ! -x "${VENV}/bin/python" ]; then
    echo "Error: expected venv at ${VENV} but python not found. Ensure the image provides /opt/venv"
    exit 1
fi

echo "Using venv: ${VENV}"
echo "Using wheel cache: ${WHEEL_DIR}"
mkdir -p "${WHEEL_DIR}" "${PIP_CACHE_DIR}"

VENV_PYTHON="${VENV}/bin/python"

echo "Updating pip, setuptools, and wheel..."
${VENV_PYTHON} -m pip install -U pip "setuptools>=70.0" wheel

# Minimum HA version. Floor is 2026.12: device infos are dataclasses
# (attribute access, not dict .get) and climate reports temperature_unit
# as a capability attribute; 2026.11 already required the native_*
# climate temperature properties and via_device_id. Core's pytest-homeassistant pins the matching
# homeassistant release. Keep in sync with hacs.json "homeassistant" +
# the CI test job. The bluetooth extra pins habluetooth, which the test
# fixtures patch.
HA_SPEC="pytest-homeassistant[bluetooth]>=2026.12.0"

echo "Building/pulling wheelhouse for Home Assistant (may take a while first run)..."
set +e
${VENV_PYTHON} -m pip wheel --wheel-dir "${WHEEL_DIR}" "${HA_SPEC}" || true
set -e

if [ -n "$(ls -A "${WHEEL_DIR}" 2>/dev/null)" ]; then
    echo "Installing Home Assistant from wheelhouse..."
    ${VENV_PYTHON} -m pip install --no-index --find-links "${WHEEL_DIR}" "${HA_SPEC}"
else
    echo "Installing Home Assistant from PyPI (this may compile wheels)..."
    ${VENV_PYTHON} -m pip install --prefer-binary "${HA_SPEC}"
fi

# Install pyisyox from local workspace if available
if [ -d "${PYISYOX_DIR}" ] && [ -f "${PYISYOX_DIR}/pyproject.toml" ]; then
    echo "Installing pyisyox from local workspace in editable mode..."
    ${VENV_PYTHON} -m pip install -e "${PYISYOX_DIR}"

    # Pyisyox carries the project-wide dev tooling pins (ruff, mypy, pylint,
    # pre-commit, codespell). Installing them here keeps /opt/venv in sync
    # with the host venv that pre-commit / VS Code's Ruff extension expect.
    if [ -f "${PYISYOX_DIR}/requirements-dev.txt" ]; then
        echo "Installing pyisyox dev tooling (ruff, mypy, pylint, pre-commit, ...)..."
        ${VENV_PYTHON} -m pip install -r "${PYISYOX_DIR}/requirements-dev.txt"
    fi
else
    echo "pyisyox directory not found at ${PYISYOX_DIR}, will use version from requirements"
fi

echo "Installing integration requirements from manifest..."
if command -v jq >/dev/null 2>&1; then
    for req in $(jq -c -r '.requirements | .[]' "${WORKSPACE_DIR}/custom_components/udi_iox/manifest.json"); do
        # Skip pyisyox if we already installed it from local workspace
        if [ -d "${PYISYOX_DIR}" ] && [[ "$req" == pyisyox* ]]; then
            echo "Skipping $req (already installed from local workspace)"
            continue
        fi
        ${VENV_PYTHON} -m pip install "$req"
    done
fi

# pyisyox's dev requirements may have pulled newer pytest/pytest-asyncio
# than pytest-homeassistant pins; reinstall its exact pins last.
echo "Re-pinning Home Assistant test dependencies..."
${VENV_PYTHON} -m pip install "${HA_SPEC}" pytest-timeout

echo "Setup complete."
echo "To activate the venv in terminal, run: source ${VENV}/bin/activate"
echo "Or configure Python path in VS Code to: ${VENV}/bin/python"
