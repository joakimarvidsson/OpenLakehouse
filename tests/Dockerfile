# Test runner image: the API image (same pinned engine libraries, including the Spark Connect client
# pyspark-client used by table maintenance and the engine suite) plus pytest.
ARG API_IMAGE=openlakehouse/api:dev
FROM ${API_IMAGE}
USER root
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi; \
    /usr/local/bin/python -m pip install --no-cache-dir -q --disable-pip-version-check \
      --target /opt/testlibs pytest==9.1.1
ENV PYTHONPATH=/opt/testlibs
USER 10001:10001
WORKDIR /src
ENTRYPOINT ["python", "-m", "pytest", "-p", "no:cacheprovider"]
