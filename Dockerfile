FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY fabricsim ./fabricsim
COPY topologies ./topologies
RUN pip install --no-cache-dir .
EXPOSE 8080 9001-9003 9100 9201-9204
CMD ["fabric-sim", "serve", "topologies/default.yaml", "--host", "0.0.0.0"]
