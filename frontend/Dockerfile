FROM node:20-alpine AS builder
WORKDIR /app

COPY package*.json ./
RUN npm ci

COPY . .
# Vite bakes VITE_* into the bundle at build time; compose passes them from .env.
# Every browser that loads the dashboard can read them, so they are not secrets (GAP-07).
ARG VITE_BACKEND_URL=http://localhost:8000
ARG VITE_PULSEAI_API_KEY=
ENV VITE_BACKEND_URL=$VITE_BACKEND_URL VITE_PULSEAI_API_KEY=$VITE_PULSEAI_API_KEY
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
	CMD wget -q -O /dev/null http://127.0.0.1/ || exit 1
CMD ["nginx", "-g", "daemon off;"]
