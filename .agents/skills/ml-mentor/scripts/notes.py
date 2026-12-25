"""Local, opt-in learner notes. Only operates inside this project's student/ directory."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import sys
import uuid

ROOT = Path(__file__).resolve().parents[4] / 'student'
PROFILE, CURRENT, PENDING = 'profile.md', 'current.md', '.pending.json'
TOPIC = r'[a-z0-9]+(?:-[a-z0-9]+)*'
ID = r'[0-9a-f]{32}'


class Conflict(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Conflict(message)


def check_topic(topic):
    require(re.fullmatch(TOPIC, topic) and len(topic) <= 64 and not re.fullmatch(
        r'con|prn|aux|nul|com[0-9]|lpt[0-9]', topic), '主题需要安全的英文短名，例如 self-attention。')
    return topic


def safe(rel):
    parts = rel.split('/')
    require(all(re.fullmatch(r'[a-zA-Z0-9_.-]+', t) and t not in ('.', '..') for t in parts), '无效档案路径。')
    p = ROOT
    for t in ['', *parts]:
        p = p / t
        require(not p.is_symlink() and not (hasattr(p, 'is_junction') and p.is_junction()), '档案路径含链接，停止访问。')
    require(p.resolve().is_relative_to(ROOT.resolve()), '档案路径越界。')
    return p


def read(rel):
    path = safe(rel)
    try:
        return path.read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return None


def write(rel, value):
    dest = safe(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name('.' + uuid.uuid4().hex + '.tmp')
    with tmp.open('x', encoding='utf-8', newline='\n') as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dest)
    require(read(rel) == value, f'回读不一致：{rel}')


@contextmanager
def locked():
    # The OS releases this lock even if a writing process is interrupted.
    with safe('.writer.lock').open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def digest(text):
    return '-' if text is None else sha256(text.encode('utf-8')).hexdigest()


def overview(topic):
    return f'topics/{check_topic(topic)}/overview.md'


def snapshot(requested=None):
    require(read(PENDING) is None, '有中断的更新，请先运行 repair；勿重复提交。')
    profile, current = read(PROFILE), read(CURRENT)
    require(profile and profile.strip(), '未初始化或个人档案损坏。不得猜测或覆盖历史。')
    active = None
    if current is None:
        require(not safe('topics').exists(), '已有专题但缺失当前进度，先核实，不能当成首次学习。')
    else:
        match = re.match(r'# 当前学习：('+TOPIC+r')\n记录：('+ID+r')\n', current)
        require(match, '当前状态不完整，请人工核实。')
        active = check_topic(match.group(1))
        require(read(f'topics/{active}/events/{match.group(2)}.md'), '缺少最新证据文件，请核实。')
    topic = requested or active
    summary = read(overview(topic)) if topic else None
    if topic:
        if not summary:
            require(topic != active and not safe(f'topics/{topic}').exists(), '缺少专题摘要，不能覆盖。')
        else:
            latest = re.match(r'# 专题：'+topic+r'\n记录：('+ID+r')\n', summary)
            require(latest and read(f'topics/{topic}/events/{latest.group(1)}.md'), '专题摘要或关联证据不完整。')
            if topic == active:
                require(latest.group(1)==match.group(2), '专题摘要与当前进度不一致，请核实。')
    base = digest(json.dumps([profile,current,topic,summary], ensure_ascii=False))
    require(read(PENDING) is None, '正在更新，请重新读取。')
    return dict(base=base, topic=topic, current=current, overview=summary, profile=profile)


def finish():
    # Only replay a known sequence; never interpret arbitrary paths from an input file.
    txn = json.loads(read(PENDING) or '{}')
    key = txn.get('id', '')
    require(re.fullmatch(ID,key), '无有效的待恢复事务。')
    if txn['topic'] is None:
        names = [f'profile-history/{key}.md', PROFILE]
    else:
        topic = check_topic(txn['topic'])
        names = [f'topics/{topic}/events/{key}.md', overview(topic), CURRENT]
    rows = txn['rows']
    require(len(rows) == len(names) and rows[0][0] == '-', '恢复记录格式不符。')
    for name,(before,after) in zip(names,rows):
        require(isinstance(after,str) and after.strip(), '恢复内容无效。')
        existing = read(name)
        if existing == after:
            continue
        require(digest(existing) == before, f'{name} 已被另一个会话或手动修改，保留现场，禁止覆盖。')
        write(name,after)
    require(all(read(n)==r[1] for n,r in zip(names,rows)), '回读失败，保留恢复记录。')
    safe(PENDING).unlink()  # Only our successfully applied transaction marker.
    return {'status':'verified','id':key}


def update(args):
    state = snapshot(getattr(args,'topic',None))
    require(state['base']==args.base, '版本过期：请重新 show 并核对差异，不得覆盖新进度。')
    key = uuid.uuid4().hex
    stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    if args.command == 'profile':
        require(args.confirm, '个人背景、偏好、长期判断变更需要确认。')
        topic = None
        previous = state['profile']
        rows = [['-', f'# 变更前档案 · {stamp}\n\n{previous}'], [digest(previous),f'# 已确认的个人档案\n\n{args.text}\n']]
    else:
        topic = args.topic
        if args.gate == 'PASS':
            require(args.reason and args.summary, '通过时必须写明依据并更新能力摘要。')
        if args.gate == 'BLOCKED':
            require(args.reason and args.resume, '暂停时必须写明原因和恢复条件。')
        if args.corrects:
            require(args.summary, '更正时必须更新能力摘要。')
            require(re.fullmatch(ID,args.corrects) and read(f'topics/{topic}/events/{args.corrects}.md'), '未找到本专题被更正的记录。')
        head = f'记录：{key}\n时间：{stamp}\n'
        progress = f'单元：{args.unit}\n准入：{args.gate}\n'
        if args.reason:
            progress += f'依据：{args.reason}\n'
        if args.resume:
            progress += f'返回点与恢复条件：{args.resume}\n'
        progress += f'下一步：{args.next}\n'
        event = (f'# {topic} · {args.unit}\n{head}\n任务：{args.task}\n实际表现：{args.evidence}\n'
                 f'已知辅助：{args.support}\n结果：{args.result}\n{progress}')
        if args.corrects:
            event += f'更正记录：{args.corrects}\n'
        old = state['overview']
        if args.summary:
            body = args.summary
        elif old:
            require('\n\n' in old, '旧摘要格式异常，核实后再提供完整摘要。')
            body = old.split('\n\n',1)[1].strip()
        else:
            body = '尚无已验证能力。'
        summary = f'# 专题：{topic}\n{head}{progress}\n{body}\n'
        current = f'# 当前学习：{topic}\n{head}{progress}'
        rows = [['-',event], [digest(old),summary], [digest(state['current']),current]]
    require(read(PENDING) is None, '存在待恢复更新。')
    write(PENDING,json.dumps(dict(id=key,topic=topic,rows=rows),ensure_ascii=False))
    return finish()


def run(args):
    for val in vars(args).values():
        if isinstance(val,str):
            require(val.strip() and '\r' not in val, '必填字段不得为空；请使用 LF 换行。')
    if args.command == 'init':
        require(args.confirm, '首次建档需先取得本人授权。')
        safe(PROFILE)
        ROOT.mkdir(exist_ok=True)
        with locked():
            require(not any(p.name != '.writer.lock' for p in ROOT.iterdir()), '已有档案或其他文件，拒绝重新初始化。')
            write(PROFILE, '# 已确认的个人档案\n\n'+args.text+'\n')
            return {'status':'initialized'}
    if not safe(PROFILE).exists() and not ROOT.exists() and args.command=='show':
        return {'status':'not_initialized'}
    if args.command=='show':
        data = snapshot(args.topic)
        if not args.profile:
            del data['profile']
        return data
    require(read(PROFILE), '尚未获得首次建档授权或缺少个人档案。')
    with locked():
        if args.command=='repair':
            return finish()
        return update(args)


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command',required=True)
    for cmd in ('init','profile'):
        part = sub.add_parser(cmd)
        part.add_argument('--confirm',action='store_true')
        part.add_argument('--text',required=True)
        if cmd=='profile':
            part.add_argument('--base',required=True)
    show = sub.add_parser('show')
    show.add_argument('--topic')
    show.add_argument('--profile',action='store_true')
    sub.add_parser('repair')
    save = sub.add_parser('save')
    for name in ('base','topic','unit','task','evidence','support','result','next'):
        save.add_argument('--'+name,required=True)
    save.add_argument('--gate',required=True,choices=['PASS','BLOCKED','UNVERIFIED','NOT_REQUIRED'])
    for name in ('reason','resume','corrects','summary'):
        save.add_argument('--'+name)
    return parser.parse_args(argv)


if __name__ == '__main__':
    try:
        print(json.dumps(run(parse()),ensure_ascii=False,indent=2))
    except (Conflict,OSError,ValueError,KeyError,IndexError,TypeError) as err:
        print(f'档案操作未确认完成：{err}',file=sys.stderr)
        sys.exit(2)
