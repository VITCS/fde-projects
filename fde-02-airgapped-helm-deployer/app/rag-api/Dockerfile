# Built on the CONNECTED side (it needs npm). Inside the air gap nobody runs npm:
# the finished image travels in the bundle.
ARG NODE_BASE=docker.io/library/node:22.23.5-alpine3.24
FROM ${NODE_BASE}
WORKDIR /app
ENV NODE_ENV=production
COPY package.json package-lock.json ./
# npm ci = install EXACTLY what package-lock.json says (reproducible builds).
RUN npm ci --omit=dev && npm cache clean --force
COPY src ./src
# Run as the unprivileged "node" user (uid 1000), never root.
USER 1000
EXPOSE 8000
CMD ["node", "src/server.js"]
