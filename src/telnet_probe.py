# -*- coding: utf-8 -*-
"""cluster telnet探测辅助（开发期工具, 后续采集源复用此连接逻辑）"""
import subprocess, threading, time, re, sys

class MiniTelnet:
    def __init__(self, host='172.20.2.36', user='root', password=''):
        self.p = subprocess.Popen(['adb', 'shell', f'nc {host} 23'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT)
        self.out = b''
        threading.Thread(target=self._rd, daemon=True).start()

    def _rd(self):
        while True:
            d = self.p.stdout.read(1)
            if not d:
                break
            self.out += d
            self._neg()

    def _neg(self):
        data, resp, i = self.out, b'', 0
        while i < len(data):
            if data[i:i+1] == b'\xff' and i+2 < len(data):
                cmd, opt = data[i+1], data[i+2]
                if cmd == 0xFD:
                    if opt == 0x18:
                        resp += b'\xff\xfb\x18\xff\xfa\x18\x00vt100\xff\xf0'
                    elif opt == 0x1F:
                        resp += b'\xff\xfb\x1f\xff\xfa\x1f\x00\x50\x00\x18\xff\xf0'
                    else:
                        resp += b'\xff\xfc' + bytes([opt])
                    i += 3
                    continue
                if cmd == 0xFB:
                    resp += b'\xff\xfe' + bytes([opt])
                    i += 3
                    continue
            i += 1
        if resp:
            try:
                self.p.stdin.write(resp)
                self.p.stdin.flush()
            except Exception:
                pass

    def send(self, s, wait=2.5):
        self.p.stdin.write(s.encode() + b'\r\n')
        self.p.stdin.flush()
        time.sleep(wait)

    def text(self):
        clean = re.sub(rb'\xff[\xfa-\xfe].{0,20}', b'', self.out)
        return clean.decode(errors='replace')

    def close(self):
        try:
            self.p.kill()
        except Exception:
            pass


def run(cmds, host='172.20.2.36'):
    tn = MiniTelnet(host)
    time.sleep(3)
    tn.send('root', 2)
    tn.send('', 3)
    for c in cmds:
        tn.send(c)
    out = tn.text()
    tn.close()
    return out


if __name__ == '__main__':
    cmds = sys.argv[1:] or ['uname -a']
    print(run(cmds)[-3000:])
