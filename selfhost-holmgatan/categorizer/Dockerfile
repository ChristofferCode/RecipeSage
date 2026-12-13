FROM python:3.13-slim
RUN pip install --no-cache-dir anthropic "psycopg[binary]" pillow
WORKDIR /app
COPY app.py veckans.py veckans.html sektioner.txt ./
USER 1000:1000
EXPOSE 8000
CMD ["python", "-u", "app.py"]
