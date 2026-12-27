# The build context is a self-hosted Hirsel kit: the static Direct compiler, its core
# packages and its native toolchain files.
FROM debian:13-slim

COPY . /opt/hirsel/
ENV PATH=/opt/hirsel:$PATH

ARG HIRSEL_REVISION
LABEL org.opencontainers.image.revision=$HIRSEL_REVISION
RUN hirsel --version
