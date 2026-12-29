FROM node:22-alpine AS frontend
WORKDIR /build
COPY frontend/package.json ./
RUN npm install
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY --from=frontend /build/dist ./static
ENV DATA_DIR=/data SAVE_DIR=/recordings STATIC_DIR=/app/static TZ=Asia/Tokyo
EXPOSE 3200
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "3200"]
