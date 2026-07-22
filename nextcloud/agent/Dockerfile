FROM busybox:1.37.0

COPY nextcloud/agent/appinfo /opt/nextcloud-agent/appinfo
COPY nextcloud/agent/lib /opt/nextcloud-agent/lib
COPY nextcloud/agent/templates /opt/nextcloud-agent/templates
COPY nextcloud/agent/js /opt/nextcloud-agent/js
COPY nextcloud/agent/css /opt/nextcloud-agent/css
COPY nextcloud/agent/img /opt/nextcloud-agent/img
COPY nextcloud/agent/README.md /opt/nextcloud-agent/README.md

RUN find /opt/nextcloud-agent -type d -exec chmod 0755 {} \; && \
    find /opt/nextcloud-agent -type f -exec chmod 0644 {} \;

CMD ["sh", "-c", "cp -a /opt/nextcloud-agent/. /target/"]
