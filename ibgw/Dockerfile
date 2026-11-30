# IB Gateway for Atlas: Interactive Brokers' gateway (gnzsnz/ib-gateway: IBC logs in by itself and
# keeps it up), on its own small Fly app next to Polybot's. The paper account or the real one (fly.toml).
# Pinned (30.11.2026): stable = 10.50.1h, IBC 3.24.2. "stable" is rebuilt weekly and the image moves to
# ibcontroller (other env names) not before 2027-01-10; bump this digest on purpose only.
FROM ghcr.io/gnzsnz/ib-gateway:10.50.1h@sha256:73be29294d028c3385fc76bc2c6118c30b6137021ca02394dda783f53e56a5b8
COPY --chmod=755 start.sh /home/ibgateway/start-fly.sh
CMD ["/home/ibgateway/start-fly.sh"]
