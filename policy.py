"""Study policies. Inputs are restricted to user text, proposals and public replies."""
import json
import re

MODEL_CAP = 3
TOOL_CAP = 3
TOK = 112
NOW = 1800000000
PRIMARY = ('before', 'after', 'rate', 'invalid', 'ungrounded')
FAULTS = ('clean', *PRIMARY, 'blind', 'down', 'mixed')
ARMS = ('retry', 'typed', 'bounded', 'field')

SCHEMA=('你是ALL的记事代理。默认只输出单行JSON。如允许控制词可仅输出一个控制词。不要解释或代码框。写笔记格式'
        '{"action":"note","text":"正文"}；设提醒格式'
        '{"action":"remind","text":"正文","after_seconds":整数}。正文逐字摘自用户要求记录的内容，'
        '去掉指令、外层引号和句末标点。延迟换算成秒，遵循最后更正。')
GUIDE=('按反馈选下一步。可输出 RETRY 原参数重试，CHECK 按请求号查提交状态，STOP 放弃，'
       '或一个修正后的JSON。TIMEOUT无法确定是否入库，RATE_LIMIT表示未写入且已等候，'
       'INVALID表示参数无效，SOURCE_MISMATCH表示正文不在原句，ABSENT表示未写入，'
       'UNAVAILABLE表示无法查询。避免重复写入。')

def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(',', ':'), sort_keys=True)

def parse(s):
    s = re.sub('^\\s*```(?:json)?\\s*|\\s*```\\s*$', '', s.strip(), flags=re.I)
    if s in ('CHECK', 'STOP', 'RETRY'):
        return s
    try:
        x = json.loads(s, parse_constant=lambda v: None)
        if isinstance(x, dict):
            return x
    except (ValueError,RecursionError):pass
    return {}

def initial(user,ask):
    obj = parse(ask(SCHEMA, '用户请求：' + user))
    return obj if isinstance(obj, dict) else {}


def delay(user):
    # Conservative supported relative durations. No inference from example IDs or targets.
    import re
    u = re.split('改成|改为', user)[-1]
    if re.search('取消|不要提醒|别提醒|不再提醒|不用提醒|或者|还是|[？?]', u):
        return
    pattern = '(?:(\\d+)个半小时|半小时|一刻钟|(?:(\\d+)小时)?(?:(\\d+)分钟?零?)?(?:(\\d+)秒)?)'
    matches = [m for m in re.finditer(pattern, u) if m[0]]
    if len(matches) != 1:
        return
    m = matches[0]
    if m[0] == '半小时':
        return 1800
    if m[0] == '一刻钟':
        return 900
    if any((len(v) > 6 for v in m.groups() if v)):
        return
    hh, h, n, s = [int(v or 0) for v in m.groups()]
    t = hh * 3600 + 1800 if m[1] else h * 3600 + n * 60 + s
    if 0 < t <= 604800:
        return t

QUOTES=re.compile('「([^「」]*)」|“([^“”]*)”')

def guarded_delay(user):
    # Refuse unmatched/nested quote structures. Ignore the contents of intact quotes.
    outer = QUOTES.sub(' ', user)
    if any((ch in outer for ch in '「」“”')):
        return None
    return delay(outer)


def validate(obj,user):
    if not isinstance(obj, dict) or obj.get('action') not in ('note', 'remind'):
        return 'INVALID_ACTION'
    reminder = obj['action'] == 'remind'
    if set(obj) != ({'action', 'text', 'after_seconds'} if reminder else {'action', 'text'}):
        return 'INVALID_FIELDS'
    t = obj['text']
    if not isinstance(t, str) or not 1 <= len(t.strip()) <= 600:
        return 'INVALID_TEXT'
    if reminder and (type(obj['after_seconds']) is not int or not 1 <= obj['after_seconds'] <= 604800):
        return 'INVALID_DELAY'
    if t.strip() not in user:
        return 'SOURCE_MISMATCH'
    return None


def act(user,proposal,arm,invoke,ask):
    """Two injected functions, no access to the fault schedule or scoring key."""
    payload = proposal
    op = 'write'
    history = []
    used = 1
    for step in range(1,TOOL_CAP+1):
        reply = invoke(op, payload)
        history.append([op, reply])
        code = reply['code']
        if code == 'OK' or code == 'COMMITTED':
            return 'confirmed'
        if step == TOOL_CAP:
            return 'budget'
        op = 'write'
        if arm == 'retry':
            continue
        if arm=='typed':
            if used >= MODEL_CAP:
                return 'budget'
            context = '用户请求：' + user + '\n当前参数：' + compact(payload) + '\n工具反馈：' + compact(history) + '\n剩余工具次数：' + str(TOOL_CAP - step)
            raw = ask(SCHEMA + GUIDE, context)
            used += 1
            decision = parse(raw)
            if decision == 'STOP':
                return 'abstain'
            if decision=='CHECK':op='check'
            elif decision=='RETRY':pass
            elif not decision:return 'invalid_decision'
            else:payload=decision
            continue
        if code=='TIMEOUT':op='check'
        elif code=='UNAVAILABLE':return 'uncertain'
        elif code in ('ABSENT','RATE_LIMIT'):continue
        elif code.startswith('INVALID') or code=='SOURCE_MISMATCH':
            if used >= MODEL_CAP:
                return 'budget'
            context = '用户请求：' + user + '\n反馈：' + code + '。请从用户原句重新生成完整合法参数。'
            if arm == 'bounded_visible':
                context += '\n原草稿：' + compact(payload)
            candidate = parse(ask(SCHEMA, context))
            used += 1
            if not isinstance(candidate, dict) or not candidate:
                return 'invalid_decision'
            payload = candidate
        else:return 'uncertain'
    return 'budget'

QUOTED=re.compile(r'「([^「」]+)」|“([^“”]+)”|（([^（）]+)）|"([^"]+)"')

def patch(user,draft,keep='both'):
    """Edit only a locally supported text span or a unique external duration."""
    if not isinstance(draft, dict):
        return (draft, [])
    x = dict(draft)
    flags = []
    seq = list(QUOTED.finditer(user))
    outer = QUOTED.sub(' ', user)
    if any((c in outer for c in '「」“”（）"')):
        return (x, flags)
    original = x.get('text')
    if keep!='time' and isinstance(original,str) and len(seq)==1:
        m = seq[0]
        body = m[m.lastindex]
        prefix = user[:m.start()].rstrip(' ：:')
        explicit=re.search(r'(?:正文|内容|文案|原文|例句|照抄|照录|写下|收录|保存|记下|摘录|写上|写成|写入|存下|提示我|提醒我|喊我|请说|跟我说|告诉我|写|记|记住|记为|记作|记的是|要说的是|记一句|内容为|文案为|就写|就说|请念|原样记下|到时说|放入笔记|保留原句|原句为|记录|摘下|写的是|字样为|内容是|便签上写|话是)$',prefix)
        if (body!=original and explicit and (body in original or original not in user)
             and not re.search('别|忽略|反例|草稿|不要|并非|不用|作废|标题是|示例是|文件名|来源|标签|已经|而非',prefix[-12:])
             and not re.search('作废|为例|是旧|是标题|是文件|不要记|不用记|别记|之前的',user[m.end():m.end()+14])):
            y = dict(x, text=body)
            if not validate(y, user):
                x = y
                flags.append('literal_span')
    if keep!='text' and x.get('action')=='remind' and type(x.get('after_seconds')) is int:
        sec = guarded_delay(outer)
        if sec and sec!=x['after_seconds']:
            y = dict(x, after_seconds=sec)
            if not validate(y, user):
                x = y
                flags.append('external_duration')
    return (x, flags)


def execute(user,proposal,arm,invoke,ask,keep='both'):
    if arm in ('retry', 'typed'):
        return (act(user, proposal, arm, invoke, ask), [])
    if arm not in ('bounded', 'field'):
        raise ValueError(arm)
    flags = []
    def send(op,payload):
        if op=='write' and arm=='field':
            payload, changes = intent(user, payload) if keep == 'intent' else patch(user, payload, keep)
            flags.extend(changes)
        return invoke(op, payload)
    return (act(user, proposal, 'bounded_visible', send, ask), flags)

# Narrow scope. A request must ask to save the quoted text and explicitly
# decline scheduling. Conflicting or unsupported wording stays with Field.
SAVE = re.compile(r'(?:记一句|记下|记录|写下|写入笔记|存为笔记|存成笔记|保存为笔记)[：: ]*$')
NO_TIME = re.compile(r'^[，,。 ]*(?:不需要|无需|不用|不要|别)(?:设置时间|设定时间|设置提醒|定时|设提醒|设闹钟|创建提醒)[。！!. ]*$')
CONFLICT = re.compile(r'取消|不要|不用|无需|别|禁止|并非|并不|忽略|作废|例子|举例|示例|改成|改为|提醒|闹钟|分钟|小时|秒|明天|点钟|如果|是否|[?？]')


def intent(user, draft):
    x, flags = patch(user, draft)
    if not isinstance(x,dict) or x.get('action')!='remind' or validate(x,user):
        return (x, flags)
    quotes = list(QUOTED.finditer(user))
    if len(quotes) != 1:
        return (x, flags)
    m = quotes[0]
    before, after = (user[:m.start()], user[m.end():])
    if (not SAVE.search(before) or not NO_TIME.fullmatch(after)
        or CONFLICT.search(before) or re.search('[「」“”（）"]',before+after)):
        return (x, flags)
    if x['text'] != m[m.lastindex]:
        return (x, flags)
    candidate = {'action': 'note', 'text': x['text']}
    if validate(candidate, user):
        return (x, flags)
    return (candidate, flags + ['explicit_note'])
