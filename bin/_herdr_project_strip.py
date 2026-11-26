"""Bounded local projection reader and four-line presentation, never an authority."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata
try:
    import regex as _grapheme
    from wcwidth import wcswidth as _cell_width
except ImportError:
    _grapheme=None
    _cell_width=None
WIDTH_POLICY='unicode-graphemes-v1' if _grapheme is not None else 'ascii-safe-v1'

SCHEMA='herdr.project-strip/1'
BINDING_SCHEMA='herdr.project-strip-binding/1'
STATES={'running':'green','approved':'green','waiting':'yellow','attention':'yellow',
        'unknown':'yellow','human_required':'red'}
MAX_BYTES=8192


class Invalid(ValueError):pass


def pairs(items):
    result={}
    for key,value in items:
        if key in result:raise Invalid('duplicate_key')
        result[key]=value
    return result


def bad_constant(value):raise Invalid('nonfinite_json')


def document(path):
    path=Path(path)
    if not path.is_absolute() or path.resolve(strict=False)!=path:raise Invalid('source_path_changed')
    before=path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_uid!=os.getuid() or before.st_nlink!=1
            or before.st_mode&0o022 or before.st_size>MAX_BYTES):raise Invalid('unsafe_source')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as stream:
        opened=os.fstat(stream.fileno());raw=stream.read(MAX_BYTES+1)
    after=path.lstat()
    stamp=lambda value:(value.st_dev,value.st_ino,value.st_size,value.st_mtime_ns,value.st_ctime_ns)
    if stamp(before)!=stamp(opened) or stamp(before)!=stamp(after) or len(raw)>MAX_BYTES:raise Invalid('source_changed_during_read')
    value=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=bad_constant)
    if not isinstance(value,dict):raise Invalid('invalid_object')
    return value,hashlib.sha256(raw).hexdigest()


def text(value,limit=240):
    if not isinstance(value,str) or not value.strip() or len(value)>limit:raise Invalid('invalid_text')
    return value


def exact(value,keys):
    if not isinstance(value,dict) or set(value)!=set(keys):raise Invalid('invalid_shape')


def validate_binding(binding):
    exact(binding,('schema','binding_id','project','origin','source'))
    if binding['schema']!=BINDING_SCHEMA:raise Invalid('unsupported_binding')
    if not isinstance(binding['binding_id'],str) or not re.fullmatch(r'[0-9a-f]{64}',binding['binding_id']):raise Invalid('invalid_binding_id')
    exact(binding['project'],('id','root','space'));exact(binding['origin'],('name','kind','session_ref'))
    for key in ('id','space'):text(binding['project'][key],64)
    for key in ('name','kind'):text(binding['origin'][key],64)
    if not re.fullmatch(r'[0-9a-f]{64}',text(binding['origin']['session_ref'],64)):raise Invalid('invalid_origin_ref')
    root=Path(binding['project']['root']);source=Path(binding['source'])
    if (not root.is_absolute() or root.resolve(strict=True)!=root or not root.is_dir()
            or not source.is_absolute() or source.resolve(strict=False)!=source
            or source==root or root not in source.parents):raise Invalid('source_outside_project_or_alias')
    return binding


def timestamp(value):
    text(value,40)
    parsed=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
    if parsed.tzinfo is None:raise Invalid('timezone_required')
    return parsed.astimezone(dt.timezone.utc)


def clean(value):
    normalized=unicodedata.normalize('NFC',str(value))
    safe=''.join(' ' if (unicodedata.category(c)[0]=='C' and c!='\u200d') or
                 unicodedata.category(c) in ('Zl','Zp') else c for c in normalized)
    if _grapheme is None:
        return ''.join(c if ord(c)<128 else unicodedata.normalize('NFKD',c).encode('ascii','ignore').decode() or '?'
                       for c in safe)[:512]
    clusters=[];size=0
    for cluster in _grapheme.findall(r'\X',safe):
        if _cell_width(cluster)<=0:continue
        if size+len(cluster)>512:break
        clusters.append(cluster);size+=len(cluster)
    return ''.join(clusters)


def cells(value):return max(0,_cell_width(value)) if _cell_width else len(value)


def clip(value,width):
    value=clean(value);result=[];used=0
    for char in (_grapheme.findall(r'\X',value) if _grapheme else value):
        count=cells(char)
        if used+count>max(0,width):break
        result.append(char);used+=count
    return ''.join(result)


def unknown(binding,reason):
    labels={'ausente':'ausente','stale':'obsoleta','clock_regressed':'com relógio incoerente',
            'origin_or_project_diverged':'de outro projeto ou origem',
            'source_changed_during_read':'em atualização','revision_regressed':'com versão regredida',
            'revision_reused':'alterada sem nova versão','future_evidence':'com horário incoerente'}
    label=labels.get(reason,'inválida')
    return dict(valid=False,tone='yellow',reason=reason,revision=None,source_sha256=None,source_readable=False,declared_state='unknown',
        current='Atenção',next_action='conferir fonte',next_owner=clean(binding['origin']['name']),
        rows=[f"PLANO   {clean(binding['project']['id'])} | desconhecido",
              'FASE    Desconhecida: fonte '+label,
              'ITEM    Desconhecido; não inferir execução ou conclusão',
              'AGORA   Atenção; próximo: conferir fonte; dono: '+clean(binding['origin']['name'])])


def snapshot(binding,*,now=None,previous_revision=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    readable=False;sha=None
    try:
        validate_binding(binding)
        doc,sha=document(binding['source'])
        readable=True
        exact(doc,('schema','binding_id','project','origin','revision','evidence','plan','phase','item','state','current','next'))
        if doc['schema']!=SCHEMA:raise Invalid('unsupported_projection')
        if doc['project']!=binding['project'] or doc['origin']!=binding['origin'] or doc['binding_id']!=binding['binding_id']:raise Invalid('origin_or_project_diverged')
        if type(doc['revision']) is not int or doc['revision']<1:raise Invalid('invalid_revision')
        if previous_revision is not None and doc['revision']<previous_revision:raise Invalid('revision_regressed')
        exact(doc['evidence'],('observed_at','valid_until','reference'))
        observed=timestamp(doc['evidence']['observed_at']);expires=timestamp(doc['evidence']['valid_until'])
        text(doc['evidence']['reference'])
        if not 0<(expires-observed).total_seconds()<=300:raise Invalid('invalid_evidence_validity')
        if observed>now+dt.timedelta(seconds=5):raise Invalid('future_evidence')
        if now>=expires:raise Invalid('stale')
        exact(doc['plan'],('id','version','label'))
        for value in doc['plan'].values():text(value)
        for key in ('phase','item','current'):text(doc[key])
        exact(doc['next'],('action','owner','actor_kind'))
        text(doc['next']['action']);text(doc['next']['owner'],64)
        if doc['next']['actor_kind'] not in ('human_owner','agent','unknown'):raise Invalid('invalid_next_actor')
        if doc['state'] not in STATES:raise Invalid('invalid_state')
        if doc['state']=='human_required' and doc['next']['actor_kind']!='human_owner':raise Invalid('human_action_not_declared')
        return dict(valid=True,tone=STATES[doc['state']],reason=None,revision=doc['revision'],source_sha256=sha,source_readable=True,declared_state=doc['state'],
            current=clean(doc['current']),next_action=clean(doc['next']['action']),next_owner=clean(doc['next']['owner']),
            rows=[f"PLANO   {clean(binding['project']['id'])} | {clean(doc['plan']['label'])} ({clean(doc['plan']['version'])})",
                  'FASE    '+clean(doc['phase']), 'ITEM    '+clean(doc['item']),
                  'AGORA   '+clean(doc['current'])+' | próximo: '+clean(doc['next']['action'])+
                  '; dono: '+clean(doc['next']['owner'])+' | evidência '+clean(doc['evidence']['observed_at'])])
    except FileNotFoundError:return unknown(binding,'ausente')
    except (OSError,ValueError,TypeError,KeyError) as exc:
        value=unknown(binding,str(exc) if isinstance(exc,Invalid) else 'inválida')
        value.update(source_readable=readable,source_sha256=sha)
        return value


class Reader:
    """Per-process observation memory; never rewrites semantic state."""
    def __init__(self,binding):
        self.binding=validate_binding(binding)
        self.revision=None;self.sha=None;self.last_wall=None;self.clock_bad=False

    def read(self,*,now=None):
        now=now or dt.datetime.now(dt.timezone.utc)
        wall=now.timestamp()
        if self.last_wall is not None and wall<self.last_wall:self.clock_bad=True
        self.last_wall=wall
        if self.clock_bad:return unknown(self.binding,'clock_regressed')
        value=snapshot(self.binding,now=now,previous_revision=self.revision)
        if value['valid']:
            if value['revision']==self.revision and value['source_sha256']!=self.sha:
                return unknown(self.binding,'revision_reused')
            self.revision=value['revision'];self.sha=value['source_sha256']
        return value


WHITE='\033[38;2;240;240;240m'
BLACK='\033[48;2;0;0;0m'
COLORS={'green':'\033[38;2;90;220;120m','yellow':'\033[38;2;245;205;75m','red':'\033[38;2;255;95;95m'}


def frame(snapshot_value,columns,rows,*,ansi=True):
    width=max(0,columns-1)
    content=list(snapshot_value['rows'])
    too_small=rows<4 or columns<40
    if rows<4:
        content=['PLANO   Atenção: altura insuficiente; estado desconhecido'][:max(0,rows)]
    elif columns<40:
        content=['PLANO   Desconhecido','FASE    Pouca largura','ITEM    Ampliar pane','AGORA   Atenção']
    else:
        content=content[:4]
        if 'next_action' in snapshot_value:
            # Reserve both next act and owner before spending cells on current text.
            budget=width-cells('AGORA   próximo: ; dono: ')
            owner=clip(snapshot_value['next_owner'],max(1,budget//2))
            action=clip(snapshot_value['next_action'],max(1,budget-cells(owner)))
            suffix='próximo: '+action+'; dono: '+owner
            remaining=width-cells('AGORA   '+suffix+' | ')
            current=clip(snapshot_value['current'],remaining) if remaining>=8 else ''
            content[3]='AGORA   '+(current+' | ' if current else '')+suffix
    if not ansi:return '\n'.join(clip(line,width) for line in content)
    output=BLACK+WHITE+'\033[2J'
    for i,line in enumerate(content):
        color=COLORS['yellow'] if too_small else COLORS[snapshot_value['tone']] if i==3 else WHITE
        output+=f'\033[{i+1};1H'+color+clip(line,width)+WHITE+'\033[K'
    return output
