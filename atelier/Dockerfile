ARG BUILD_FROM
FROM ${BUILD_FROM}
# font-liberation: label PDFs that don't embed their fonts (Helvetica/Arial/Times) still print their text
RUN apk add --no-cache python3 poppler-utils font-liberation tzdata
COPY server.py emag_sync.py emag_awb.py label_printer.py tracking.py hours.py print_queue.py auto_labels.py payouts.py emag_stock.py epr.py anaf.py inbox.py invoices.py /app/
COPY www /app/www
WORKDIR /app
CMD [ "python3", "/app/server.py" ]
