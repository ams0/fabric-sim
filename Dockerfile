FROM node:22-slim AS ui
WORKDIR /src/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY fabricsim ./fabricsim
COPY --from=ui /src/fabricsim/ui_dist ./fabricsim/ui_dist
COPY topologies ./topologies
RUN pip install --no-cache-dir .
EXPOSE 8080 9001-9300
CMD ["fabric-sim", "serve", "topologies/default.yaml", "--host", "0.0.0.0"]
