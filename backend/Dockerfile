FROM golang:1.27-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o /out/kepler ./cmd/kepler

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /out/kepler /usr/local/bin/kepler
USER nonroot:nonroot
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/kepler"]
CMD ["serve"]
