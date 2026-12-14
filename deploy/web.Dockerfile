FROM node:22-bookworm-slim AS build
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
COPY LICENSE NOTICE /build/
COPY licenses/ /build/licenses/
COPY backend/app/assets/INK-LICENSES.txt backend/app/assets/HANDWRITING-LICENSE.txt /build/backend/app/assets/
RUN npm run build

FROM nginx:stable-alpine
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /build/frontend/dist /usr/share/nginx/html
