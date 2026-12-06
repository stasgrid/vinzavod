#!/usr/bin/env bash
set -euo pipefail

runtime_context=$(mktemp -d)
trap 'rm -rf -- "$runtime_context"' EXIT
while read -r sha address; do
  filename=${address##*/}
  curl --fail --silent --show-error --location "$address" -o "$runtime_context/$filename"
  printf '%s  %s\n' "$sha" "$runtime_context/$filename" | sha256sum --check -
done <<'WHEELS'
30a95cb2b00b94b4ec4fd5d41de047598c60e0db26fd43bd9154152cc380b282 https://files.pythonhosted.org/packages/eb/84/0ea715e106cc80a89aca36e34dd6685fa1ee75da9546d41a1d87356efb9f/psycopg_binary-3.3.9-cp312-cp312-musllinux_1_2_x86_64.whl
d2d7d04a1ce6dab4f5b27316bea3b52585cafa2f2d631e5b09dd69823f5c26f6 https://files.pythonhosted.org/packages/52/5d/a7957d1b5484f8e5094a15b1a400929324f978b670bd4a95179e1a012ec2/psycopg-3.3.9-py3-none-any.whl
f0fa19c6845758ab08074a0cfa8b7aecb71c999ca73d62883bc25cc018c4e548 https://files.pythonhosted.org/packages/18/67/36e9267722cc04a6b9f15c7f3441c2363321a3ea07da7ae0c0707beb2a9c/typing_extensions-4.15.0-py3-none-any.whl
WHEELS

cat > "$runtime_context/Dockerfile" <<'DOCKERFILE'
FROM python:3.12-alpine
COPY *.whl /tmp/wheels/
RUN python -m pip install --no-index --no-cache-dir --no-deps /tmp/wheels/*.whl && rm -rf /tmp/wheels
DOCKERFILE
docker build --network=none -t software-factory/python-postgres:3.12 "$runtime_context"
docker run --rm --network=none software-factory/python-postgres:3.12 python -c 'import psycopg; print(psycopg.__version__)'
