ARG BUILD_FROM
FROM ${BUILD_FROM}
RUN apk add --no-cache python3 poppler-utils
COPY server.py emag_sync.py emag_awb.py label_printer.py /app/
COPY www /app/www
WORKDIR /app
CMD [ "python3", "/app/server.py" ]
