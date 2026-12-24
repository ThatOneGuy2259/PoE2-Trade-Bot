FROM python:3.11-slim

# ca-certificates so outbound TLS to Discord, GGG and poe2scout verifies (slim may omit it).
# fonts-dejavu-core is the typeface the Discord pictures are drawn in (render.py).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY poe2bot ./poe2bot
RUN pip install --no-cache-dir .

# MARKET_DB_PATH is the database. DB_PATH is the pre-overhaul one, read once on first start
# to carry the alert channel over. The portal listens on every interface *inside* the
# container; it is reachable from outside only if the run command publishes the port.
ENV MARKET_DB_PATH=/data/market.db DB_PATH=/data/poe2bot.db \
    PORTAL_HOST=0.0.0.0 PORTAL_PORT=8787 PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8787
CMD ["python", "-m", "poe2bot.main"]
