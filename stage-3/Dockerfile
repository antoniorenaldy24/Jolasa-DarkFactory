FROM python:3.12-slim AS test
WORKDIR /app
COPY *.py /app/
COPY tests /app/tests
RUN python -m unittest discover -s tests -v

FROM python:3.12-slim
RUN addgroup --system app
RUN adduser --system --ingroup app app
RUN mkdir -p /data
RUN chown app:app /data
WORKDIR /app
COPY --chown=app:app *.py /app/
ENV PORT=8080 EXPOSURE_DB=/data/exposure.db
EXPOSE 8080
VOLUME ["/data"]
USER app
CMD ["python", "app.py"]
