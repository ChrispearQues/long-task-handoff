#!/usr/bin/env python3
"""任务队列：把长任务交给 worker agent，主会话不被占住。

  jobq.py submit --title "标题" --task "给 worker 的完整指令" [--out DIR] [--kind agent] [--max-min 8] [--max-retries 1]
  jobq.py next --worker W1        # worker 领取一个（flock 原子领取，多 tick 重叠也不会重复领）
  jobq.py complete <id> --result "一行结论" [--file PATH] [--allow-missing]
  jobq.py fail <id> --error "原因"   # 未达最大重试次数会自动重新排队
  jobq.py delivered <id>            # 标记「附件已由对话会话真正发出」（投递校验钩子）
  jobq.py list [--all]
  jobq.py show <id>
  jobq.py reap                    # 按每个任务自己的 max_min 判超时

状态: ~/.openclaw/state/jobq.json ；每个任务目录: ~/.openclaw/jobs/<id>/
并发安全: 所有「读-改-写」都在文件锁(fcntl.flock)内完成，所以即使两个 worker tick
重叠（补跑、手动跑撞 cron），也只有一个能领到同一个任务。
"""
import argparse, json, os, secrets, sys, time
from datetime import datetime, timedelta

try:
    import fcntl  # POSIX；Windows 没有，退化为无锁（仅本机单进程时安全）
except ImportError:
    fcntl = None

STATE = os.path.expanduser(os.environ.get('JOBQ_STATE', '~/.openclaw/state/jobq.json'))
ROOT = os.path.expanduser(os.environ.get('JOBQ_ROOT', '~/.openclaw/jobs'))
STALE_MIN = int(os.environ.get('JOBQ_STALE_MIN', '45'))


def now():
    return datetime.now().strftime('%Y-%m-%d %H:%M')


class Locked:
    """在独占文件锁内做 read-modify-write；退出时原子回写并释放锁。"""

    def __enter__(self):
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        self.fh = open(STATE, 'a+')
        if fcntl:
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        self.fh.seek(0)
        try:
            self.data = json.load(self.fh)
        except Exception:
            self.data = {}
        return self

    def __exit__(self, *exc):
        self.fh.seek(0)
        self.fh.truncate()
        json.dump(self.data, self.fh, ensure_ascii=False, indent=1)
        self.fh.flush()
        try:
            os.fsync(self.fh.fileno())
        except Exception:
            pass
        if fcntl:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()
        return False


def read_state():
    """只读快照（共享锁，不会读到写一半的内容）。"""
    try:
        with open(STATE) as fh:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_SH)
            try:
                return json.load(fh)
            except Exception:
                return {}
    except FileNotFoundError:
        return {}


def submit(title, task, out, kind, max_min, max_retries):
    jid = time.strftime('%m%d%H%M') + '-' + secrets.token_hex(2)
    jdir = os.path.join(ROOT, jid)
    os.makedirs(jdir, exist_ok=True)
    open(os.path.join(jdir, 'TASK.md'), 'w').write(f'# {title}\n\n{task}\n')
    abs_out = os.path.abspath(out) if out else jdir
    with Locked() as L:
        L.data[jid] = {'id': jid, 'title': title, 'task': task, 'kind': kind, 'dir': jdir,
                       'out': abs_out,
                       'status': 'pending', 'created': now(), 'max_min': max_min,
                       'max_retries': max_retries, 'attempts': 0,
                       'started': None, 'finished': None, 'result': None, 'file': None,
                       'error': None, 'worker': None, 'delivered': None}
    print(f'已提交 {jid}  {title}')
    print(f'  任务文件: {jdir}/TASK.md')
    print(f'  输出目录: {abs_out}')
    return 0


def next_job(worker):
    payload = None
    with Locked() as L:
        for jid, j in sorted(L.data.items()):
            if j['status'] == 'pending':
                j.update({'status': 'running', 'started': now(),
                          'worker': worker or 'w1',
                          'attempts': int(j.get('attempts') or 0) + 1})
                payload = dict(j)
                break
        if payload is None:
            print('NO_JOB')
            return 0
    # 任务正文在锁外打印，避免持锁过久
    print(f'JOB {payload["id"]}')
    print(f'TITLE {payload["title"]}')
    print(f'DIR {payload["dir"]}')
    print(f'OUT {payload["out"]}')
    print(f'MAXMIN {payload["max_min"]}')
    print(f'ATTEMPT {payload["attempts"]}/{int(payload.get("max_retries") or 0) + 1}')
    print('---TASK---')
    print(payload['task'])
    print('---END---')
    return 0


def complete(jid, result, file, allow_missing=False):
    path = os.path.abspath(file) if file else None
    if path and not os.path.exists(path) and not allow_missing:
        print(f'拒绝标记完成：产物文件不存在 {path}（确认无误可加 --allow-missing）')
        return 3
    with Locked() as L:
        j = L.data.get(jid)
        if not j:
            print('没有这个任务')
            return 2
        j.update({'status': 'done', 'finished': now(), 'result': result,
                  'file': path, 'error': None})
    print(f'完成 {jid}: {result}')
    if path:
        print(f'  产物: {path}')
        print(f'  ⚠️ 附件要由对话会话在普通回复里发出；发完跑 `jobq.py delivered {jid}` 记账')
    return 0


def fail(jid, error):
    with Locked() as L:
        j = L.data.get(jid)
        if not j:
            print('没有这个任务')
            return 2
        attempts = int(j.get('attempts') or 0)
        max_retries = int(j.get('max_retries') or 0)
        if attempts <= max_retries:
            j.update({'status': 'pending', 'started': None, 'worker': None,
                      'error': f'第 {attempts} 次失败：{error}（自动重试中）'})
            requeue = True
        else:
            j.update({'status': 'failed', 'finished': now(), 'error': error})
            requeue = False
    if requeue:
        print(f'{jid} 第 {attempts} 次失败，已重新排队（{attempts}/{max_retries} 次重试）：{error}')
    else:
        print(f'失败 {jid}: {error}')
    return 0


def delivered(jid):
    with Locked() as L:
        j = L.data.get(jid)
        if not j:
            print('没有这个任务')
            return 2
        j['delivered'] = now()
    print(f'{jid} 已标记为「附件已送达」')
    return 0


def show(jid):
    j = read_state().get(jid)
    if not j:
        print('没有这个任务')
        return 2
    for k in ('id', 'title', 'status', 'created', 'started', 'finished',
              'attempts', 'max_retries', 'result', 'file', 'delivered', 'error', 'worker', 'out'):
        if j.get(k) is not None:
            print(f'{k}: {j[k]}')
    print('---TASK---')
    print(j['task'])
    return 0


def list_jobs(all_=False):
    d = read_state()
    if not d:
        print('队列空')
        return 0
    rows = sorted(d.values(), key=lambda x: x['created'], reverse=True)
    if not all_:
        rows = [r for r in rows if r['status'] in ('pending', 'running')] or rows[:5]
    for r in rows:
        extra = ''
        if r.get('attempts'):
            extra += f"  ↩{r['attempts']}"
        if r.get('delivered'):
            extra += '  ✓送'
        print(f"{r['id']}  {r['status']:<8} {r['created']}  {r['title']}"
              + (f"  → {r['result']}" if r.get('result') else '')
              + (f"  ✗ {r['error']}" if r.get('error') else '')
              + extra)
    return 0


def reap():
    n = 0
    with Locked() as L:
        for j in L.data.values():
            if j['status'] == 'running' and j.get('started'):
                try:
                    st = datetime.strptime(j['started'], '%Y-%m-%d %H:%M')
                except Exception:
                    continue
                limit = int(j.get('max_min') or STALE_MIN) + 2  # 任务自报上限 + 2 分钟宽限
                if datetime.now() - st > timedelta(minutes=limit):
                    j.update({'status': 'stale',
                              'error': f'超过 {limit} 分钟未完成（max_min={j.get("max_min")}）'})
                    n += 1
    print(f'标记 {n} 个超时任务为 stale')
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd')
    s = sub.add_parser('submit')
    s.add_argument('--title', required=True)
    s.add_argument('--task', required=True)
    s.add_argument('--out')
    s.add_argument('--kind', default='agent')
    s.add_argument('--max-min', type=int, default=8)
    s.add_argument('--max-retries', type=int, default=1)
    s = sub.add_parser('next')
    s.add_argument('--worker', default='w1')
    s = sub.add_parser('complete')
    s.add_argument('id')
    s.add_argument('--result', required=True)
    s.add_argument('--file')
    s.add_argument('--allow-missing', action='store_true')
    s = sub.add_parser('fail')
    s.add_argument('id')
    s.add_argument('--error', required=True)
    s = sub.add_parser('delivered')
    s.add_argument('id')
    s = sub.add_parser('show')
    s.add_argument('id')
    s = sub.add_parser('list')
    s.add_argument('--all', action='store_true')
    sub.add_parser('reap')
    a = ap.parse_args()
    if a.cmd == 'submit': return submit(a.title, a.task, a.out, a.kind, a.max_min, a.max_retries)
    if a.cmd == 'next': return next_job(a.worker)
    if a.cmd == 'complete': return complete(a.id, a.result, a.file, a.allow_missing)
    if a.cmd == 'fail': return fail(a.id, a.error)
    if a.cmd == 'delivered': return delivered(a.id)
    if a.cmd == 'show': return show(a.id)
    if a.cmd == 'list': return list_jobs(a.all)
    if a.cmd == 'reap': return reap()
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main())
