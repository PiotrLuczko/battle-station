# Dockerfile for IRC Anti-Flood Bot

FROM python:3.12-slim

WORKDIR /app

COPY . .

# No external dependencies needed
RUN python -m pip install --no-cache-dir -r requirements.txt || true

# Set default command
CMD ["python3", "antiflood.py"]

# Usage: docker run -it irc-antiflood-bot irc.server.com 6667 MyBot #channel