#!/usr/bin/env bash
set -euo pipefail

export PORT="${PORT:-10000}"
export SETUHAUL_API_URL=http://127.0.0.1:8080

cat <<'NGINX' | envsubst '${PORT}' > /tmp/setuhaul-nginx.conf
events {}

http {
    map $http_upgrade $connection_upgrade {
        default upgrade;
        ''      close;
    }

    server {
        listen ${PORT};
        # Render terminates HTTPS before forwarding to this internal port.
        absolute_redirect off;

        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 3600s;

        location = / { return 302 /driver/; }
        location = /driver { return 302 /driver/; }
        location = /operations { return 302 /operations/; }
        location = /health { proxy_pass http://127.0.0.1:8080; }
        location /driver/ { proxy_pass http://127.0.0.1:8501; }
        location /operations/ { proxy_pass http://127.0.0.1:8502; }
    }
}
NGINX

python -m uvicorn backend.app:app --host 127.0.0.1 --port 8080 &
api_pid=$!
python -m streamlit run frontend/app.py --server.address 127.0.0.1 \
    --server.port 8501 --server.baseUrlPath driver --server.headless true &
driver_pid=$!
python -m streamlit run frontend/coordinator.py --server.address 127.0.0.1 \
    --server.port 8502 --server.baseUrlPath operations --server.headless true &
ops_pid=$!
nginx -c /tmp/setuhaul-nginx.conf -g 'daemon off;' &
proxy_pid=$!

trap 'exit 0' INT TERM
trap 'kill "$api_pid" "$driver_pid" "$ops_pid" "$proxy_pid" 2>/dev/null || true' EXIT
wait -n
