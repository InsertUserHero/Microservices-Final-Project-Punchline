# Build from the repo root:
#   docker build -f services/web-client/Dockerfile -t punchline/web-client .
FROM node:22-alpine AS build
WORKDIR /app
COPY services/web-client/package.json services/web-client/package-lock.json ./
RUN npm ci
COPY services/web-client/index.html services/web-client/vite.config.js ./
COPY services/web-client/src ./src
RUN npm run build

FROM nginx:1.27-alpine
COPY services/web-client/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
