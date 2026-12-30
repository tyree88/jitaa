# The dashboard and its gateway for a team on its own server. See docs/deploy.md.
FROM node:26-trixie-slim AS build
WORKDIR /jitaa/dashboard
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --omit=dev
COPY dashboard ./
RUN npx next build && rm -rf .next/cache
# Node needs this library, which the Python image does not have.
RUN cp -L /usr/lib/*/libatomic.so.1 /usr/local/lib/

FROM python:3.14-slim-trixie
COPY --from=build /usr/local/bin/node /usr/local/bin/
COPY --from=build /usr/local/lib/libatomic.so.1 /usr/local/lib/
RUN ldconfig && node --version && python3 --version
WORKDIR /jitaa
COPY LICENSE NOTICE ./
COPY src src
COPY sdk/python sdk/python
COPY --from=build /jitaa/dashboard dashboard
# The program can write to /data only: the owners' key hashes, the connections and the recent activity.
RUN useradd --uid 10001 --no-create-home --home-dir /data jitaa && install -d -o jitaa -m 700 /data
USER jitaa
VOLUME /data
WORKDIR /jitaa/dashboard
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 EA_LISTEN=0.0.0.0 EA_DATA_DIR=/data EA_OWNER_KEYS=/data/owners.json
EXPOSE 3100
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD ["node","-e","fetch('http://127.0.0.1:3100/healthz').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
CMD ["node","server.mjs"]
