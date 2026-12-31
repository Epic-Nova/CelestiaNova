FROM stalwartlabs/stalwart:v1.4.0@sha256:268bd7156574885e3ef61bda9875a3cf264210461a006930543af978854c1353
COPY bootstrap-registry /run/bootstrap
USER 2000:2000
ENTRYPOINT ["/usr/local/bin/stalwart","--config","/run/secrets/config.json"]
