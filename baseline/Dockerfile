# The classic always-on server used as the comparison baseline.
# Build from the aws_invoice/ directory so src/invoice.py is in the context:
#   docker build -f baseline/Dockerfile -t classic-invoice-server .
#   docker run --rm -p 8080:8080 classic-invoice-server
FROM python:3.14-slim

WORKDIR /app

# The same business logic the Lambda runs; no third-party dependencies.
COPY src/invoice.py ./src/invoice.py
COPY baseline/server.py ./baseline/server.py

ENV PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080

# One process, one request at a time. This is the point of the comparison,
# not an oversight: scaling it up means choosing and paying for a bigger box.
CMD ["python", "baseline/server.py"]
