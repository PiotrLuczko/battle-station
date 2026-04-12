# Dockerfile for IRC Anti-Flood Bot

FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY antiflood.py test_antiflood.py ./

ENTRYPOINT ["python3", "antiflood.py"]

# Usage: docker run -it --rm irc-antiflood-bot irc.server.com 6667 MyBot '#channel'
