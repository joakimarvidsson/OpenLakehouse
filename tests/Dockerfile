# Test runner image: the API image (same pinned engine libraries) plus pytest and the Spark Connect
# client for the engine suite (test_07_engines). The client's other requirements (pandas, pyarrow,
# numpy, grpcio, protobuf, zstandard, pyyaml) are pinned in the API image already.
ARG API_IMAGE=openlakehouse/api:dev
FROM ${API_IMAGE}
USER root
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi; \
    /usr/local/bin/python -m pip install --no-cache-dir -q --disable-pip-version-check \
      --target /opt/testlibs pytest==9.1.1 \
 && /usr/local/bin/python -m pip install --no-cache-dir -q --disable-pip-version-check --no-deps \
      --target /opt/testlibs pyspark-client==4.1.3 grpcio-status==1.84.0 googleapis-common-protos==1.75.5
ENV PYTHONPATH=/opt/testlibs
USER 10001:10001
WORKDIR /src
ENTRYPOINT ["python", "-m", "pytest", "-p", "no:cacheprovider"]
