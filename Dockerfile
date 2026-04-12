# Dockerfile for IRC Anti-Flood Bot

FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY battle_station.py test_battle_station.py ./

ENTRYPOINT ["python3", "battle_station.py"]

# Usage: docker run -it --rm battle-station --server irc.server.com --port 6667 --nick MyBot --channel '#channel'
