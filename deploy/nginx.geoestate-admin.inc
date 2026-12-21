# INCLUDE ONLY in HTTPS server after certificate validation; never in HTTP server.
location = /admin { return 303 /admin/; }
location ^~ /admin/ {
    access_log off;
    client_max_body_size 8k;
    proxy_pass http://127.0.0.1:18732;
    proxy_set_header Host $http_host;
    proxy_set_header X-GeoEstate-Scheme $scheme;
    proxy_set_header Forwarded "";
    proxy_set_header X-Forwarded-Host "";
    proxy_set_header X-Forwarded-For "";
    proxy_set_header X-Forwarded-Proto "";
    proxy_set_header X-Real-IP "";
    proxy_read_timeout 8s;
    proxy_buffering off;
}
