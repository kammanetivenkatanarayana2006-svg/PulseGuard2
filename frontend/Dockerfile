# PulseGuard frontend — build with Vite, serve the static bundle with nginx.
# No backend secrets belong in this image; the API base URL is a build-time
# public value only (VITE_API_BASE_URL). The same value renders the CSP
# connect-src origin, so the browser policy matches the configured API.
FROM node:22-alpine AS build

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
RUN npm run build
RUN node scripts/render-nginx-config.mjs "${VITE_API_BASE_URL}" nginx.generated.conf

FROM nginx:1.27-alpine

COPY --from=build /app/nginx.generated.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
