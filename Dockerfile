# Gunakan image Python Alpine yang sangat ringan dan efisien
FROM python:3.12-alpine

# Tentukan direktori kerja di dalam container
WORKDIR /app

# Salin file requirements.txt
COPY requirements.txt .

# Instal dependensi Python (tidak butuh build-dependencies karena semuanya pure python)
RUN pip install --no-cache-dir -r requirements.txt

# Salin script bot, file environment, dan file database (jika ada data awal)
COPY v6.py .
COPY .env .

# Jalankan bot
CMD ["python", "v6.py"]
