FROM busybox:1.37.0-musl@sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d
RUN mkdir /www && echo ready >/www/index.html
CMD ["httpd", "-f", "-p", "8080", "-h", "/www"]
