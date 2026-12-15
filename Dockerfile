FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY mail.pro.py .

ENV IMAP_SERVER=""
ENV USERNAME=""
ENV PASSWORD=""
ENV BASE_SAVE_DIR="/data/archive"

CMD ["python", "mail.pro.py"]