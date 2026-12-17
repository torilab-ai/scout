"""Android UI hierarchy observation and bounded device actions through ADB."""
from __future__ import annotations
from dataclasses import dataclass
from contextlib import contextmanager
import hashlib
import json
import re
import shlex
import uuid
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from ..core.config import screen_recording_enabled

BOUNDS = re.compile(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]')
SENSITIVE = re.compile(r'password|passcode|pin|email|username|e-mail|account', re.I)
GENERIC_LABELS = {'background','root','decor view','decorview','content','container','view'}
# EditText and its framework subclasses (AutoCompleteTextView, MultiAutoCompleteTextView, SearchView$SearchAutoComplete).
TEXT_INPUT_CLASS = re.compile(r'EditText|AutoCompleteTextView')

def text_input_class(cls:str) -> bool:
    return bool(TEXT_INPUT_CLASS.search(cls or ''))

# Longest text Scout types in one entry: room for 300- and 500-character field-limit tests (the text model's own
# limit is the same), while still refusing runaway values.
INPUT_LIMIT = 1000

class DeviceError(RuntimeError):
    pass

@dataclass(frozen=True)
class Element:
    index: str
    role: str
    label: str
    resource_id: str
    class_name: str
    value: str
    bounds: tuple[int,int,int,int]
    operations: tuple[str,...]
    sensitive: bool
    password: bool = False
    focused: bool = False
    checked: bool = False
    checkable: bool = False
    enabled: bool = True

    @property
    def signature(self) -> tuple[str,str,str,tuple[int,int,int,int],bool,bool,bool]:
        return self.resource_id,self.class_name,self.label,self.bounds,self.checked,self.checkable,self.focused

    @property
    def center(self) -> tuple[int,int]:
        x1,y1,x2,y2=self.bounds
        return (x1+x2)//2,(y1+y2)//2

    def public(self) -> dict:
        return dict(index=self.index,role=self.role,label=self.label,resource_id=self.resource_id,value='<redacted>' if self.sensitive and self.value else self.value,operations=list(self.operations),checked=self.checked if self.checkable else None,checkable=self.checkable,focused=self.focused,enabled=self.enabled)

@dataclass
class Screen:
    xml: str
    elements: list[Element]
    text: str
    fingerprint: str
    width: int
    height: int

Rect = tuple[int,int,int,int]


class TargetCovered(DeviceError):
    """The chosen control has no point a tap would reach; nothing was tapped."""
ROW_MARGIN = 16  # px around a covering row of controls, for its container's padding
CLEARANCE = 48  # px from any cover that counts as comfortably tappable


def _inside(x:int,y:int,rect:Rect)->bool:
    return rect[0]<=x<rect[2] and rect[1]<=y<rect[3]


def _overlaps(a:Rect,b:Rect)->bool:
    return a[0]<b[2] and b[0]<a[2] and a[1]<b[3] and b[1]<a[3]


def _distance(point:tuple[int,int],rect:Rect)->float:
    dx=max(rect[0]-point[0],0,point[0]-rect[2]);dy=max(rect[1]-point[1],0,point[1]-rect[3])
    return (dx*dx+dy*dy)**.5


def _same_row(a:Rect,b:Rect)->bool:
    """Side-by-side controls of about the same height: their vertical overlap is at least half the taller one."""
    return min(a[3],b[3])-max(a[1],b[1])>=.5*max(a[3]-a[1],b[3]-b[1])


def _contains(outer:Rect,inner:Rect)->bool:
    return outer[0]<=inner[0] and outer[1]<=inner[1] and outer[2]>=inner[2] and outer[3]>=inner[3]


def tap_point(element:Element,screen:Screen|None,blocked:tuple[Rect,...]|list[Rect]=())->tuple[int,int]:
    """Point inside `element` that a tap would actually reach.

    Excludes `blocked` areas (system bars) and interactive elements listed after the target that partly overlap it:
    later nodes are drawn on top, e.g. a floating bottom bar over the last row of a list. Such an element covers its
    whole row of controls (the bar's container takes the touch too). An overlay that contains the
    whole target is ignored, because the observed tree cannot tell an overlay from a container. Raises DeviceError when
    every candidate point is covered, so a covered control is never tapped through another one.
    """
    left,top,right,bottom=element.bounds
    covers=[tuple(rect) for rect in blocked if _overlaps(element.bounds,tuple(rect))]
    if screen is not None:
        index=next((i for i,item in enumerate(screen.elements) if item.signature==element.signature),None)
        if index is not None:
            later=[item.bounds for item in screen.elements[index+1:] if 'TAP' in item.operations
                   and not _contains(item.bounds,element.bounds) and not _contains(element.bounds,item.bounds)]
            # A neighbour in the target's own row (iOS tab items whose frames overlap by a few points) owns the
            # shared strip, whichever side it is on: cover just that neighbour, never the target's own row.
            earlier=[item.bounds for item in screen.elements[:index] if 'TAP' in item.operations
                     and not _contains(item.bounds,element.bounds) and not _contains(element.bounds,item.bounds)]
            for rect in earlier+later:
                if _overlaps(rect,element.bounds) and _same_row(rect,element.bounds):covers.append(tuple(rect))
            for rect in later:
                if not _overlaps(rect,element.bounds) or _same_row(rect,element.bounds):continue
                # A row of controls drawn on top (tab bar, toolbar) usually sits on a container that also takes the
                # touch but is not itself tappable in the tree: cover the row's whole band, with a small margin.
                row=[other for other in later if other[1]<rect[3] and rect[1]<other[3]]
                covers.append((min(r[0] for r in row)-ROW_MARGIN,min(r[1] for r in row)-ROW_MARGIN,
                               max(r[2] for r in row)+ROW_MARGIN,max(r[3] for r in row)+ROW_MARGIN))
    if not covers:return element.center
    width=max(1,right-left);height=max(1,bottom-top)
    fractions=(.5,.35,.65,.2,.8,.08,.92)
    candidates=sorted(((left+round(width*fx),top+round(height*fy)) for fx in fractions for fy in fractions),
                      key=lambda point:abs(point[0]-element.center[0])+abs(point[1]-element.center[1]))
    free=[point for point in candidates if not any(_inside(*point,rect) for rect in covers)]
    if free:
        # Prefer points well clear of every cover (a sliver between two bars is easy to miss), then the most central.
        clearance=lambda point:min(min(_distance(point,rect) for rect in covers),CLEARANCE)
        return max(free,key=lambda point:(clearance(point),-abs(point[0]-element.center[0])-abs(point[1]-element.center[1])))
    raise TargetCovered(f'The target {element.label or element.resource_id or "element"} is covered by other controls or system bars; not tapping it.')


TOUCH_MARGIN={'Android':24,'iOS':8,'Web':4}  # px / pt a small control's touch area can reach past its bounds


def clear_press_point(screen:Screen,rect:Rect,margin:int)->tuple[int,int]:
    """A point inside `rect` (plain text, not a control) clear of every tappable control and its touch margin.

    Text often sits beside small buttons whose touch area reaches past their bounds (a Reply link under a comment
    took a press at the comment's centre). Raises TargetCovered when no such point exists; never presses through.
    """
    near=[(left-margin,top-margin,right+margin,bottom+margin) for left,top,right,bottom in
          (item.bounds for item in screen.elements if 'TAP' in item.operations)]
    near=[box for box in near if _overlaps(box,rect)]
    return tap_point(Element('text','text','','','text','',rect,('TAP',),False),None,near)


def point_element(label:str,x:int,y:int)->Element:
    """A one-point target for an action resolved to a point rather than a control (the bounds centre on it)."""
    return Element('text','text',label,'','text','',(x,y,x+1,y+1),('TAP',),False)


IOS_SCROLL_TYPES = {'XCUIElementTypeScrollView','XCUIElementTypeCollectionView','XCUIElementTypeTable'}


def _clip(rect:Rect,screen:Screen)->Rect|None:
    clipped=(max(0,rect[0]),max(0,rect[1]),min(screen.width,rect[2]),min(screen.height,rect[3]))
    return clipped if clipped[2]>clipped[0] and clipped[3]>clipped[1] else None


def _node_rect(a:dict)->Rect|None:
    if 'bounds' in a:
        match=BOUNDS.fullmatch(a['bounds'])
        return tuple(map(int,match.groups())) if match else None
    try:x,y,w,h=(float(a.get(key,'0')) for key in ('x','y','width','height'))
    except ValueError:return None
    return round(x),round(y),round(x+w),round(y+h)


def _text_nodes(root:ET.Element,screen:Screen,text:str,prefix:bool=False):
    """(node, clipped bounds) of every visible node whose own text or label matches, outside text fields."""
    wanted=text.strip()
    for node in root.iter():
        a=node.attrib
        if 'bounds' in a:  # Android UiAutomator node
            # Text being typed is not a target: a press there would land in the field, not on posted content.
            if a.get('displayed','true')=='false' or text_input_class(a.get('class','')):continue
            labels={a.get('text','').strip(),a.get('content-desc','').strip()}
        elif 'x' in a and 'width' in a:  # iOS XCUITest element
            if a.get('visible')=='false' or a.get('type',node.tag) in {'XCUIElementTypeTextField','XCUIElementTypeTextView','XCUIElementTypeSearchField','XCUIElementTypeSecureTextField'}:continue
            labels={a.get('label','').strip(),a.get('value','').strip(),a.get('name','').strip()}
        else:continue
        rect=_node_rect(a)
        if rect is None or not (any(label.startswith(wanted) for label in labels if label) if prefix else wanted in labels):continue
        clipped=_clip(rect,screen)
        if clipped:yield node,clipped


def text_rects(screen:Screen,text:str,prefix:bool=False)->list[Rect]:
    """On-screen bounds of every visible node whose own text (or accessibility label) is exactly `text`
    (or starts with it, with prefix=True).

    Lets an action target text that is not an interactive control, such as a comment body a long press acts on.
    Android bounds are pixels; iOS bounds are points, like every other iOS coordinate.
    """
    try:root=ET.fromstring(screen.xml)
    except ET.ParseError:return []
    return list(dict.fromkeys(rect for _,rect in _text_nodes(root,screen,text,prefix)))


def scroll_areas(screen:Screen,text:str)->list[Rect]|None:
    """On-screen bounds of the nearest scrollable container around each match of `text` (None: no such text).

    Lets a swipe stay inside a list whose rows are not controls, such as a chat, instead of crossing the screen.
    """
    try:root=ET.fromstring(screen.xml)
    except ET.ParseError:return None
    parents={child:node for node in root.iter() for child in node}
    found=False;areas:list[Rect]=[]
    for node,_ in _text_nodes(root,screen,text):
        found=True
        while node is not None and node.get('scrollable')!='true' and node.get('type',node.tag) not in IOS_SCROLL_TYPES:node=parents.get(node)
        rect=_clip(_node_rect(node.attrib) or (0,0,0,0),screen) if node is not None else None
        if rect and rect not in areas:areas.append(rect)
    return areas if found else None


class AndroidDevice:
    backend = 'adb'
    platform = 'Android'

    def close(self) -> None:
        """Release backend resources (ADB has no per-run session)."""

    def __init__(self,serial:str,adb:str='adb'):
        self.serial=serial
        self.adb=adb
        self._screen_size:tuple[int,int]|None=None
        self._screen_size_read_at=0.0
        self.screen_size_cache_seconds=2.0
        self.last_observation_timings:dict[str,int]={}
        self.last_wait_timings:dict[str,int]={}
        self.last_content_wait_timings:dict[str,int]={}
        self.last_screenshot_timings:dict[str,object]={}
        self.last_size_lookup_ms=0

    @staticmethod
    def connected(adb:str='adb') -> list[str]:
        output=subprocess.run([adb,'devices'],capture_output=True,text=True,check=True,timeout=12).stdout
        return [line.split()[0] for line in output.splitlines()[1:] if line.strip().endswith('\tdevice')]

    def command(self,*args:str,timeout:float=15,check:bool=True) -> subprocess.CompletedProcess[bytes]:
        result=subprocess.run([self.adb,'-s',self.serial,*args],capture_output=True,timeout=timeout)
        if check and result.returncode:
            raise DeviceError(f'ADB command failed ({args[0]}): {result.stderr.decode(errors="replace")[:300]}')
        return result

    @contextmanager
    def suppress_credential_prompts(self):
        """Temporarily disable Android autofill and credential providers for a run."""
        keys=('autofill_service','credential_service','credential_service_primary')
        listing=self.command('shell','settings','list','secure').stdout.decode(errors='replace')
        original={}
        for line in listing.splitlines():
            key,separator,value=line.partition('=')
            if separator and key in keys:original[key]=value
        changed=[]
        try:
            for key in keys:
                # adb shell drops an empty argv item; quoted empty text survives remote parsing.
                self.command('shell','settings','put','secure',key,"''")
                changed.append(key)
                current=self.command('shell','settings','get','secure',key).stdout.decode(errors='replace').strip()
                if current:
                    raise DeviceError(f'Could not disable Android {key} for this run.')
            yield
        finally:
            errors=[]
            for key in reversed(changed):
                try:
                    current=self.command('shell','settings','get','secure',key).stdout.decode(errors='replace').strip()
                    if current:continue # Do not overwrite a setting changed during the run.
                    if key in original:self.command('shell','settings','put','secure',key,shlex.quote(original[key]))
                    else:self.command('shell','settings','delete','secure',key)
                    restored=self.command('shell','settings','get','secure',key).stdout.decode(errors='replace').strip()
                    if restored != original.get(key,'null'):
                        raise DeviceError(f'Android {key} restoration could not be verified.')
                except (DeviceError,subprocess.TimeoutExpired) as exc:
                    errors.append(f'{key}: {exc}')
            if errors:raise DeviceError('Could not restore Android credential settings: '+', '.join(errors))

    @contextmanager
    def suppress_notification_prompt(self, package:str):
        """Temporarily grant then silence Android 13+ notifications to avoid its runtime prompt."""
        if not package or not re.fullmatch(r'[A-Za-z0-9_.-]{3,240}',package):
            raise ValueError('A valid package is required to suppress notification prompts.')
        details=self.command('shell','dumpsys','package',package,timeout=20).stdout.decode(errors='replace')
        permission='android.permission.POST_NOTIFICATIONS'
        state=re.search(rf'{re.escape(permission)}: granted=(true|false)',details)
        if not state:
            # Older Android versions or apps that do not request notifications have no such prompt.
            yield
            return
        was_granted=state.group(1)=='true'
        appops=self.command('shell','cmd','appops','get',package,'POST_NOTIFICATION',check=False).stdout.decode(errors='replace')
        mode_match=re.search(r'POST_NOTIFICATION:\s*(\w+)',appops)
        original_mode=mode_match.group(1).lower() if mode_match else None
        permission_changed=False
        appop_changed=False
        try:
            if not was_granted:
                self.command('shell','pm','grant',package,permission,timeout=15)
                permission_changed=True
                updated=self.command('shell','dumpsys','package',package,timeout=20).stdout.decode(errors='replace')
                if not re.search(rf'{re.escape(permission)}: granted=true',updated):
                    raise DeviceError('Could not temporarily grant Android notification permission for this run.')
            if original_mode!='ignore':
                self.command('shell','cmd','appops','set',package,'POST_NOTIFICATION','ignore',timeout=15)
                appop_changed=True
            yield
        finally:
            errors=[]
            if appop_changed:
                try:
                    if original_mode:self.command('shell','cmd','appops','set',package,'POST_NOTIFICATION',original_mode,timeout=15)
                    else:self.command('shell','cmd','appops','set',package,'POST_NOTIFICATION','default',timeout=15)
                except (DeviceError,subprocess.TimeoutExpired) as exc:
                    errors.append(f'POST_NOTIFICATION app-op: {exc}')
            if permission_changed:
                try:
                    self.command('shell','pm','revoke',package,permission,timeout=15)
                except (DeviceError,subprocess.TimeoutExpired) as exc:
                    errors.append(f'{permission}: {exc}')
            if errors:raise DeviceError('Could not restore Android notification settings: '+', '.join(errors))

    def device_time(self) -> str:
        """The device's own clock as ISO 8601 with its UTC offset, to the second (one ADB call)."""
        from datetime import datetime
        raw=self.command('shell','date','+%Y-%m-%dT%H:%M:%S%z',timeout=5).stdout.decode(errors='replace').strip()
        try:return datetime.strptime(raw,'%Y-%m-%dT%H:%M:%S%z').isoformat()
        except ValueError:raise DeviceError('The device clock could not be read.') from None

    def density(self) -> int:
        """Screen density in dpi (the override when one is set), read once per device object; 0 when unknown."""
        cached=getattr(self,'_density',None)
        if cached is None:
            out=self.command('shell','wm','density',timeout=5,check=False).stdout.decode(errors='replace')
            numbers=re.findall(r'\d+',out)
            cached=self._density=int(numbers[-1]) if numbers else 0
        return cached

    def epoch(self) -> float:
        """The device clock in epoch seconds, the time base of `logcat -v epoch`."""
        raw=self.command('shell','date','+%s',timeout=5).stdout.decode(errors='replace').strip()
        if not raw.isdigit():raise DeviceError('The device clock could not be read.')
        return float(raw)

    def failure_log(self,since:float) -> str:
        """Crash and ANR records logged since `since` (device epoch seconds): ActivityManager's events and the crash
        buffer's Java and native stacks, nothing else. Parsed by scout_mobile.contracts.app_failures."""
        return self.command('logcat','-d','-v','epoch','-b','events','-b','crash','-T',f'{since:.3f}',
                            'am_crash:I','am_anr:I','AndroidRuntime:E','DEBUG:F','*:S',timeout=10,check=False).stdout.decode(errors='replace')

    def device_timezone(self) -> str:
        return self.command('shell','getprop','persist.sys.timezone',timeout=5,check=False).stdout.decode(errors='replace').strip()[:60]

    def installed(self,package:str) -> bool:
        return bool(self.command('shell','pm','path',package,check=False).stdout.strip())

    def launch(self,package:str) -> None:
        if not self.installed(package):
            raise DeviceError(f'Package {package} is not installed on {self.serial}.')
        self.command('shell','monkey','-p',package,'-c','android.intent.category.LAUNCHER','1',timeout=20)

    def foreground(self) -> str:
        data=self.command('shell','dumpsys','activity','activities',timeout=15).stdout.decode(errors='replace')
        match=re.search(r'(?:mResumedActivity|topResumedActivity).*? ([\w.]+)/[\w.$]+',data)
        return match.group(1) if match else ''

    def size(self) -> tuple[int,int]:
        if self._screen_size is not None and time.monotonic()-self._screen_size_read_at<self.screen_size_cache_seconds:
            return self._screen_size
        data=self.command('shell','wm','size').stdout.decode(errors='replace')
        m=re.search(r'(?:Override|Physical) size: (\d+)x(\d+)',data)
        self._screen_size=(int(m.group(1)),int(m.group(2))) if m else (1080,1920)
        self._screen_size_read_at=time.monotonic()
        return self._screen_size

    def observe(self,retries:int=2) -> Screen:
        last=None
        total_started=time.perf_counter()
        timings={'uiautomator_dump_ms':0,'xml_transfer_ms':0,'parse_ms':0,'retries':0}
        # UiAutomator briefly reports "null root node" while a window is (re)attaching, e.g. right after launch.
        transient_budget=3
        attempt=0
        while attempt<retries:
            attempt+=1
            try:
                started=time.perf_counter()
                # `uiautomator dump` exits 0 even when it fails ("ERROR: could not get idle state" on animated
                # screens) and leaves the previous file behind; never read a dump from an earlier observation.
                self.command('shell','rm','-f','/sdcard/window.xml',timeout=10)
                dump=self.command('shell','uiautomator','dump','/sdcard/window.xml',timeout=18)
                timings['uiautomator_dump_ms']+=round((time.perf_counter()-started)*1000)
                message=(dump.stdout+dump.stderr).decode(errors='replace')
                if 'ERROR' in message:raise DeviceError('uiautomator dump failed: '+message.strip()[:200])
                started=time.perf_counter()
                raw=self.command('exec-out','cat','/sdcard/window.xml',timeout=12).stdout.decode('utf-8',errors='replace')
                timings['xml_transfer_ms']+=round((time.perf_counter()-started)*1000)
                started=time.perf_counter()
                root=ET.fromstring(raw)
                screen=self._parse(root,raw)
                timings['parse_ms']+=round((time.perf_counter()-started)*1000)
                timings['screen_size_lookup_ms']=self.last_size_lookup_ms
                timings['total_ms']=round((time.perf_counter()-total_started)*1000)
                self.last_observation_timings=timings
                return screen
            except (ET.ParseError,DeviceError,subprocess.TimeoutExpired) as exc:
                last=exc
                timings['retries']+=1
                if 'null root node' in str(exc) and transient_budget>0:
                    transient_budget-=1;attempt-=1;time.sleep(1.0);continue
                time.sleep(.3)
        timings['total_ms']=round((time.perf_counter()-total_started)*1000)
        self.last_observation_timings=timings
        raise DeviceError(f'Could not observe Android hierarchy: {last}')

    def _parse(self,root:ET.Element,raw:str) -> Screen:
        size_started=time.perf_counter()
        width,height=self.size()
        self.last_size_lookup_ms=round((time.perf_counter()-size_started)*1000)
        elements=[]
        texts=[]
        spatial_labels=[]
        for candidate in root.iter('node'):
            a=candidate.attrib
            label=a.get('text','').strip() or a.get('content-desc','').strip()
            bounds=BOUNDS.fullmatch(a.get('bounds',''))
            if label and label.casefold() not in GENERIC_LABELS and bounds and a.get('displayed','true')!='false':
                spatial_labels.append((label[:160],tuple(map(int,bounds.groups()))))
        def label_of(node:ET.Element) -> str:
            own=node.attrib.get('text','').strip() or node.attrib.get('content-desc','').strip()
            if own:return own[:160]
            for descendant in node.iter():
                if descendant is node:continue
                child=descendant.attrib.get('text','').strip() or descendant.attrib.get('content-desc','').strip()
                if child:return child[:160]
            return node.attrib.get('resource-id','').rsplit('/',1)[-1][:160]
        for node in root.iter('node'):
            a=node.attrib
            value=a.get('text','').strip()
            if value:texts.append(value)
            bounds=BOUNDS.fullmatch(a.get('bounds',''))
            if a.get('displayed','true')=='false' or not bounds:continue
            rect=tuple(map(int,bounds.groups()))
            if rect[2]<=rect[0] or rect[3]<=rect[1]:continue
            cls=a.get('class','')
            editable=text_input_class(cls) or a.get('editable')=='true'
            tappable=a.get('clickable')=='true' or a.get('checkable')=='true' or editable
            if not tappable:continue
            label=label_of(node)
            if label.casefold() in GENERIC_LABELS:
                label=''
            if not label:
                # Some apps expose a clickable container and its visible label as separate
                # accessibility nodes. Associate only text geometrically inside that control.
                x1,y1,x2,y2=rect
                contained=[(candidate,(cx1+cx2)//2,(cy1+cy2)//2) for candidate,(cx1,cy1,cx2,cy2) in spatial_labels if x1<=((cx1+cx2)//2)<=x2 and y1<=((cy1+cy2)//2)<=y2]
                if contained:
                    label=min(contained,key=lambda item:abs(item[1]-(x1+x2)//2)+abs(item[2]-(y1+y2)//2))[0]
                if not label:
                    # When the app omits a field's content-desc, a short heading aligned
                    # above a compact clickable surface can still ground its meaning.
                    cx=(x1+x2)//2;cy=(y1+y2)//2
                    headings=[(candidate,(cx1+cx2)//2,cy2) for candidate,(cx1,cy1,cx2,cy2) in spatial_labels if len(candidate)<=48 and cy2<=cy and abs(((cx1+cx2)//2)-cx)<=max(96,width//5)]
                    if headings:
                        label=min(headings,key=lambda item:(cy-item[2])+abs(item[1]-cx))[0]
            if not label:
                label=a.get('resource-id','').rsplit('/',1)[-1][:160]
            if editable and value:
                label=a.get('content-desc','').strip() or a.get('resource-id','').rsplit('/',1)[-1] or '<editable field>'
            sensitive=editable or a.get('password')=='true' or bool(SENSITIVE.search(f'{label} {a.get("resource-id","")}'))
            operations=[]
            # TYPE_TEXT focuses editable elements itself; exposing TAP as a separate
            # choice often leaves Jev looping on the focused field instead of typing.
            if tappable and not editable and a.get('enabled','true')!='false':operations.append('TAP')
            if editable:operations.append('TYPE_TEXT')
            role='textbox' if editable else 'button' if 'Button' in cls else 'control'
            password=a.get('password')=='true'
            checkable=a.get('checkable')=='true'
            elements.append(Element(str(len(elements)+1),role,'<credential field>' if password else label,a.get('resource-id',''),cls,value,rect,tuple(operations),sensitive,password,a.get('focused')=='true',a.get('checked')=='true',checkable,a.get('enabled','true')!='false'))
            if len(elements)>=100:break
        joined_text=' '.join(texts)
        # Page text is sent to the selector; sensitive EditText values are removed later by Agent._public_screen.
        semantic=json.dumps({'text':texts,'elements':[(e.role,e.label,e.value,e.bounds,e.operations,e.checked,e.checkable,e.focused,e.enabled) for e in elements]},ensure_ascii=False)
        digest=hashlib.sha256(semantic.encode()).hexdigest()[:16]
        return Screen(raw,elements,' · '.join(texts)[:8000],digest,width,height)

    def screenshot(self,path:Path) -> None:
        started=time.perf_counter()
        data=self.command('exec-out','screencap','-p',timeout=15).stdout
        if not data.startswith(b'\x89PNG'):
            raise DeviceError('Screenshot was not a PNG.')
        path.write_bytes(data)
        self.last_screenshot_timings={'total_ms':round((time.perf_counter()-started)*1000),'source':'adb'}

    @contextmanager
    def screen_recording(self, output:Path):
        """Capture a bounded, low-bitrate Android screen recording for one runner segment."""
        if not screen_recording_enabled():
            yield
            return
        output.mkdir(parents=True, exist_ok=True)
        name=f"screen-recording-{time.time_ns()}.mp4"
        remote=f"/sdcard/Movies/jev-{uuid.uuid4().hex}.mp4"
        pid=None
        try:
            self.command('shell','mkdir','-p','/sdcard/Movies',timeout=10)
            started=self.command('shell',f'screenrecord --time-limit 180 --bit-rate 750000 {remote} >/dev/null 2>&1 & echo $!',timeout=10,check=False)
            match=re.search(rb'\b(\d+)\b',started.stdout)
            if started.returncode==0 and match:pid=match.group(1).decode()
            yield
        finally:
            if pid:
                try:
                    self.command('shell','kill','-INT',pid,timeout=10,check=False)
                    time.sleep(.8)
                    destination=output/name
                    pulled=self.command('pull',remote,str(destination),timeout=25,check=False)
                    if pulled.returncode or not destination.is_file() or destination.stat().st_size==0:
                        destination.unlink(missing_ok=True)
                except (DeviceError,subprocess.TimeoutExpired,OSError):
                    (output/name).unlink(missing_ok=True)
                finally:
                    self.command('shell','rm','-f',remote,timeout=10,check=False)

    def tap(self,element:Element,screen:Screen|None=None) -> None:
        x,y=tap_point(element,screen) if screen is not None else element.center
        self.command('shell','input','tap',str(x),str(y))

    def long_press(self,element:Element,screen:Screen|None,hold_ms:int) -> None:
        """Press and hold one point, as a finger opening a context menu does (a zero-length swipe)."""
        x,y=tap_point(element,screen) if screen is not None else element.center
        self.command('shell','input','swipe',str(x),str(y),str(x),str(y),str(int(hold_ms)))

    def type_text(self,element:Element,value:str) -> None:
        if not value or len(value)>INPUT_LIMIT:
            raise DeviceError(f'Input text must be 1–{INPUT_LIMIT} characters.')
        if not re.fullmatch(r'[A-Za-z0-9@._+!#$&*()=:/?\- ]+',value):
            raise DeviceError('ADB text input cannot safely type this value. Use a test account with supported ASCII characters.')
        if not element.focused:self.tap(element)
        if element.value:self._clear_focused_field(len(element.value)+4)
        # adb shell re-parses its arguments, and the allowed characters include $, & and parentheses.
        self.command('shell','input','text',shlex.quote(value.replace(' ','%s')))
        # Samsung's IME can finish committing characters after `input text` exits.
        time.sleep(1.2)
        if not element.password:
            deadline=time.monotonic()+5
            while True:
                current=self.observe()
                if any(e.role=='textbox' and e.value==value.strip() for e in current.elements):break # Observed values are trimmed.
                if time.monotonic()>=deadline:
                    raise DeviceError('Text entry did not settle to the requested value.')
                time.sleep(.3)

    def clear_text(self,element:Element) -> str:
        """Empty a field with key events and return the transport used."""
        if not element.focused:self.tap(element)
        self._clear_focused_field(len(element.value)+4)
        return 'adb'

    def restart_app(self,package:str) -> None:
        """Force-stop and reopen the app. Login and app data are kept."""
        self.command('shell','am','force-stop',package)
        time.sleep(.5)
        self.launch(package)
        # The launcher stays in front briefly, and the run's package boundary would read that as leaving the app.
        deadline=time.monotonic()+20
        while self.foreground()!=package:
            if time.monotonic()>=deadline:
                raise DeviceError('The app did not return to the foreground after restarting.')
            time.sleep(.2)

    def press_enter(self) -> None:
        self.command('shell','input','keyevent','66')

    def _clear_focused_field(self,count:int) -> None:
        """Delete both ways: MOVE_END only reaches the end of the caret's line in a multi-line field."""
        self.command('shell','input','keyevent','123') # MOVE_END
        for keycode in ('67','112'): # DEL, FORWARD_DEL
            for start in range(0,count,100):
                self.command('shell','input','keyevent',*[keycode]*min(100,count-start))

    def swipe(self,direction:str,width:int,height:int) -> None:
        x=width//2
        y1,y2=(int(height*.75),int(height*.3)) if direction=='up' else (int(height*.3),int(height*.75))
        self.swipe_coordinates(x,y1,x,y2,320)

    def swipe_coordinates(self,x1:int,y1:int,x2:int,y2:int,duration_ms:int) -> None:
        self.command('shell','input','swipe',str(x1),str(y1),str(x2),str(y2),str(duration_ms))

    def drag_coordinates(self,x1:int,y1:int,x2:int,y2:int,duration_ms:int,hold_ms:int) -> None:
        raise DeviceError('Explicit drag hold requires the Appium adapter; no ADB fallback was attempted.')

    def swipe_scrollable_next_item(self,width:int,height:int,screen:Screen|None=None) -> dict:
        """Swipe through the largest accessible content viewport when available."""
        viewport=(0,0,width,int(height*.70))
        source='fallback_content_region'
        if screen and screen.xml:
            try:
                candidates=[]
                for node in ET.fromstring(screen.xml).iter('node'):
                    match=BOUNDS.fullmatch(node.get('bounds',''))
                    if node.get('scrollable')!='true' or node.get('enabled')=='false' or not match:continue
                    left,top,right,bottom=map(int,match.groups())
                    bounds=(max(0,left),max(0,top),min(width,right),min(height,bottom))
                    left,top,right,bottom=bounds
                    if right-left>=width*.5 and bottom-top>=height*.3:candidates.append(bounds)
                if candidates:
                    viewport=max(candidates,key=lambda b:(b[2]-b[0])*(b[3]-b[1]))
                    source='accessibility_scrollable_bounds'
            except ET.ParseError:
                pass
        left,top,right,bottom=viewport
        # Swipe through the content center so edge overlays or neighboring
        # gesture regions do not consume an instruction-driven gesture.
        x=left+(right-left)//2
        gesture={'start':[x,top+int((bottom-top)*.90)],'end':[x,top+int((bottom-top)*.10)],'duration_ms':300,'viewport':list(viewport),'source':source}
        self.swipe_coordinates(x,gesture['start'][1],x,gesture['end'][1],gesture['duration_ms'])
        return gesture

    def terminate(self, package: str) -> None:
        self.command('shell', 'am', 'force-stop', package)

    def keyboard_shown(self) -> bool | None:
        """Whether the on-screen keyboard is up, from `dumpsys input_method` (mInputShown); None when it cannot be read."""
        try:out=self.command('shell','dumpsys','input_method',timeout=5,check=False).stdout.decode('utf-8','replace')
        except (DeviceError,OSError,subprocess.SubprocessError):return None
        found=re.search(r'\bmInputShown=(true|false)\b',out)
        return None if found is None else found.group(1)=='true'

    def hide_keyboard(self, field: Element | None = None) -> None:
        # Back closes the keyboard only while it is up; otherwise the app gets it, and a form screen answers with
        # its leave dialog (Twomi's create flow: "Discard Changes"). Unknown state keeps the old Back.
        if self.keyboard_shown() is False:return
        self.back()

    def back(self) -> None:
        self.command('shell','input','keyevent','4')

    def background_app(self,package:str,milliseconds:int) -> None:
        """Send the app to the background with Home, wait, then bring its task back to the front."""
        self.command('shell','input','keyevent','3')
        time.sleep(milliseconds/1000)
        self.launch(package)

    # After the first changed read, keep reading for up to this long until two reads match, so a half-animated
    # screen is not returned. 0 for ADB: `uiautomator dump` already waits for the UI to go idle, and a read costs
    # about 2.4 s. Backends that read without waiting for idle set a budget.
    settle_budget_seconds=0.0
    settle_poll_seconds=.1

    def wait_for_change(self,previous:Screen,timeout:float=4,until_text:str|None=None) -> Screen:
        """Read until the screen differs from `previous`, then confirm it has settled.

        With `until_text`, read until that text (case-insensitive, page text or a control label) is on screen instead of
        until any change, so a step that names the screen it expects needs no separate wait after this one.
        """
        deadline=time.monotonic()+timeout
        needle=until_text.casefold() if until_text else None
        def arrived(screen:Screen)->bool:
            if needle is None:return screen.fingerprint!=previous.fingerprint
            return needle in ' '.join([screen.text,*[e.label for e in screen.elements]]).casefold()
        started=time.perf_counter()
        count=0
        observe_ms=0
        last=None
        while time.monotonic()<deadline:
            time.sleep(.25)
            last=self.observe()
            count+=1
            observe_ms+=self.last_observation_timings.get('total_ms',0)
            if arrived(last):break
        # The last poll is already a fresh observation; only observe again if no poll ran.
        if last is None:
            last=self.observe()
            count+=1
            observe_ms+=self.last_observation_timings.get('total_ms',0)
        settle_reads=0
        settled=None
        found=arrived(last)
        if self.settle_budget_seconds>0 and last.fingerprint!=previous.fingerprint and (needle is None or found):
            # Bounded on its own clock: a change seen just before the deadline still gets confirmed, and a screen
            # that never stops changing (a live counter) costs at most the budget.
            settle_deadline=time.monotonic()+self.settle_budget_seconds
            settled=False
            while time.monotonic()<settle_deadline:
                time.sleep(self.settle_poll_seconds)
                current=self.observe()
                settle_reads+=1
                observe_ms+=self.last_observation_timings.get('total_ms',0)
                settled=current.fingerprint==last.fingerprint
                last=current  # The newest read, so element bounds are as fresh as possible.
                if settled:break
        self.last_wait_timings={'polls':count,'observe_total_ms':observe_ms,'total_ms':round((time.perf_counter()-started)*1000)}
        if settled is not None:self.last_wait_timings.update(settle_reads=settle_reads,settled=settled)
        if needle is not None:self.last_wait_timings['text_found']=arrived(last)
        return last

    def wait_for_content(self,timeout:float=20) -> Screen:
        """Wait for content and a settled accessibility hierarchy after launch."""
        started=time.perf_counter()
        deadline=time.monotonic()+max(0,timeout)
        last=self.observe()
        observations=1
        observe_ms=self.last_observation_timings.get('total_ms',0)
        stable=0
        while time.monotonic()<deadline:
            time.sleep(.35)
            current=self.observe()
            observations+=1
            observe_ms+=self.last_observation_timings.get('total_ms',0)
            if current.fingerprint==last.fingerprint and (current.text.strip() or current.elements):
                stable+=1
                if stable>=1:
                    self.last_content_wait_timings={'observations':observations,'observe_total_ms':observe_ms,'total_ms':round((time.perf_counter()-started)*1000)}
                    return current
            else:stable=0
            last=current
        self.last_content_wait_timings={'observations':observations,'observe_total_ms':observe_ms,'total_ms':round((time.perf_counter()-started)*1000)}
        return last
