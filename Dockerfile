FROM python:3.8-buster
WORKDIR /spotifyutils
COPY . .
RUN pip3 install .[discord]
ENV PATH=/spotifyutils/.local/bin:$PATH