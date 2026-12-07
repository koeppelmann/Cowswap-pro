"""Static research reports with gzip/ETag caching and a paced same-origin snapshot-refresh request."""
import argparse
from functools import partial
import gzip
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from cache import RefreshRequests
import networks
from run import ALIASES

NETWORKS=set(networks.ORDER)
HASHED_ASSET=re.compile(r'\.[0-9a-f]{12}\.(?:js|css)$')
COMPRESSIBLE=re.compile(r'\.(?:json|js|css|html|svg)$',re.I)
LOOPBACK_HOSTS={'127.0.0.1','localhost','::1','[::1]'}
GZIP_MIN_BYTES=1024


class ReportServer(ThreadingHTTPServer):
    daemon_threads=True

    def finish_request(self,request,client_address):
        request.settimeout(30)
        super().finish_request(request,client_address)


class ReportHandler(SimpleHTTPRequestHandler):
    def __init__(self,*args,refresh_root,**kwargs):
        self.refresh_root=Path(refresh_root)
        super().__init__(*args,**kwargs)

    def _refresh_target(self):
        # <alias>/refresh (single-network, legacy) or <alias>/<network>/refresh (multichain).
        parts=urlsplit(self.path).path.strip('/').split('/')
        if len(parts)<2 or parts[0] not in ALIASES or parts[-1]!='refresh':return None
        mid=parts[1:-1]
        if not mid:return RefreshRequests(self.refresh_root)
        if len(mid)==1 and mid[0] in NETWORKS:return RefreshRequests(self.refresh_root/mid[0])
        return None

    def _is_refresh(self):
        return self._refresh_target() is not None

    def send_response(self,code,message=None):
        self._status_code=code
        super().send_response(code,message)

    def end_headers(self):
        self.send_header('X-Content-Type-Options','nosniff')
        status=getattr(self,'_status_code',200)
        if self.command in ('GET','HEAD'):
            path=urlsplit(self.path).path
            if 200<=status<300 and HASHED_ASSET.search(path):
                self.send_header('Cache-Control','public, max-age=31536000, immutable')
            elif not getattr(self,'_cache_control_sent',False):
                self.send_header('Cache-Control','no-store' if status>=400 else 'no-cache')
        super().end_headers()

    def list_directory(self,path):
        self.send_error(404,'File not found')
        return None

    def reply(self,status,data):
        raw=json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Cache-Control','no-store')
        self._cache_control_sent=True
        self.send_header('Content-Length',str(len(raw)))
        self.send_header('Connection','close')
        if status==429:self.send_header('Retry-After',str(data['retry_after']))
        self.end_headers()
        if self.command!='HEAD':self.wfile.write(raw)
        self.close_connection=True

    def _refresh_allowed(self):
        # The refresh POST must come from the viewer page itself (not a cross-site
        # request). Direct/local use compares the Origin host to our own Host. Behind
        # a reverse proxy that terminates TLS and mounts us under a path (the Next.js
        # /orderbook rewrite on cowswap.koeppelmann.dev), the browser's Origin uses the
        # public https host while our Host is the loopback upstream, so also accept an
        # explicit VIEWER_PUBLIC_ORIGIN, and only consult X-Forwarded-Host when our
        # direct Host is loopback.
        origin=self.headers.get('Origin')
        if not origin:return False
        try:parsed=urlsplit(origin)
        except ValueError:return False
        if parsed.scheme not in ('http','https') or not parsed.netloc:return False
        allowed=os.environ.get('VIEWER_PUBLIC_ORIGIN')
        if allowed and origin==allowed:return True
        direct_host=self.headers.get('Host','').split(',')[0].strip()
        forwarded=self.headers.get('X-Forwarded-Host','').split(',')[0].strip()
        try:direct_name=urlsplit('http://'+direct_host).hostname if direct_host else None
        except ValueError:return False
        host=forwarded if (forwarded and direct_name in LOOPBACK_HOSTS) else direct_host
        return bool(host) and parsed.netloc==host

    def _serve_static(self,head_only=False):
        local=self.translate_path(self.path)
        if os.path.isdir(local):
            for idx in ('index.html','index.htm'):
                cand=os.path.join(local,idx)
                if os.path.isfile(cand):
                    if not urlsplit(self.path).path.endswith('/'):
                        return False
                    local=cand;break
            else:
                return False
        if not os.path.isfile(local):
            return False
        try:
            st=os.stat(local)
        except OSError:
            return False
        etag=f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        inm=self.headers.get('If-None-Match','')
        if etag in inm:
            self.send_response(304)
            self.send_header('ETag',etag)
            self.send_header('Vary','Accept-Encoding')
            self.end_headers()
            return True
        accept_enc=self.headers.get('Accept-Encoding','')
        use_gzip='gzip' in accept_enc.lower() and st.st_size>=GZIP_MIN_BYTES and bool(COMPRESSIBLE.search(local))
        try:
            raw=Path(local).read_bytes()
        except OSError:
            return False
        payload=gzip.compress(raw,compresslevel=5) if use_gzip else raw
        self.send_response(200)
        self.send_header('Content-Type',self.guess_type(local))
        self.send_header('ETag',etag)
        self.send_header('Vary','Accept-Encoding')
        if use_gzip:self.send_header('Content-Encoding','gzip')
        self.send_header('Content-Length',str(len(payload)))
        self.send_header('Last-Modified',self.date_time_string(st.st_mtime))
        self.end_headers()
        if not head_only:self.wfile.write(payload)
        return True

    def do_POST(self):
        target=self._refresh_target()
        if target is None:
            self.reply(404,{'status':'not_found'});return
        if not self._refresh_allowed():
            self.reply(403,{'status':'same_origin_required'});return
        try:length=int(self.headers.get('Content-Length','0'))
        except ValueError:self.reply(400,{'status':'invalid_length'});return
        if self.headers.get('Transfer-Encoding') or length!=0:
            self.reply(413,{'status':'body_too_large'});return
        status,data=target.request();self.reply(status,data)

    def do_GET(self):
        self._cache_control_sent=False
        if self._is_refresh():self.reply(405,{'status':'post_required'});return
        if self._serve_static(head_only=False):return
        super().do_GET()

    def do_HEAD(self):
        self._cache_control_sent=False
        if self._is_refresh():self.reply(405,{'status':'post_required'});return
        if self._serve_static(head_only=True):return
        super().do_HEAD()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,required=True)
    parser.add_argument('--bind',required=True)
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--cache-root',type=Path,required=True)
    args=parser.parse_args();os.umask(0o002)
    handler=partial(ReportHandler,directory=str(args.directory),refresh_root=args.cache_root)
    ReportServer((args.bind,args.port),handler).serve_forever()


if __name__=='__main__':main()
