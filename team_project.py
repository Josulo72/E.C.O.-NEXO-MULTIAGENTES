"""Shared project operations. Provider identity never grants a tool or a permission."""
import eco_limits
import base64
import codecs
import itertools
import errno
import struct
import difflib
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path, PurePosixPath

BLOCK = 64 * 1024
local_desktop = False
PAGE = 8000
HIDDEN = {"node_modules", "__pycache__", "venv", "dist", "build", "credentials.json",
          "auth.json", "id_rsa", "id_ed25519", "secrets.json", "secrets.yaml"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS team_roots(
 run_id INTEGER PRIMARY KEY, root TEXT NOT NULL, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file_intent(
 run_id INTEGER PRIMARY KEY, manifest TEXT NOT NULL, phase TEXT NOT NULL,
 operations TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS team_blocks(
 token TEXT NOT NULL,part INTEGER NOT NULL,data BLOB NOT NULL,PRIMARY KEY(token,part)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS team_attachments(
 run_id INTEGER NOT NULL REFERENCES runs(id), name TEXT NOT NULL, content TEXT NOT NULL,
 PRIMARY KEY(run_id,name));
CREATE TABLE IF NOT EXISTS team_jobs(
 run_id INTEGER NOT NULL, job TEXT NOT NULL, spec TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'queued', report TEXT NOT NULL DEFAULT '',
 verdict TEXT NOT NULL DEFAULT '', PRIMARY KEY(run_id,job));
CREATE TABLE IF NOT EXISTS team_checks(run_id INTEGER,job TEXT,payload TEXT NOT NULL, PRIMARY KEY(run_id,job));
CREATE TABLE IF NOT EXISTS team_edits(
 run_id INTEGER NOT NULL, job TEXT NOT NULL, path TEXT NOT NULL,
 original TEXT, content TEXT NOT NULL, PRIMARY KEY(run_id,path));
"""

ENGINE_HOME=Path(__file__).resolve().parent
HIDDEN.update({"agents.md","claude.md","gemini.md","browser-activation.json","launcher-ticket",
               "session.key","session-key","settings.json","auth.json","tokens.json","instance.lock",
               "settings.sqlite3","tasks.sqlite3","pc.sqlite3","config.toml","agent-config",
               "credentials","secrets","orchestrator","orquestador","agents","agentes"})
PRIVATE=re.compile(r"(?:agent|agente|orchestrator|orquestador|secrets?|credentials?|tokens?|auth|settings)"
                   r"(?:[-_.]|\d|$)|(?:.*\.)?(?:env|key|pem|p12|pfx|sqlite3?|db)(?:$|[-.])",re.I)


def canonical_folder(value):
    path=Path(value)
    if not path.is_absolute() or ".." in path.parts or (os.name=="nt" and path.drive.startswith("\\\\")):
        raise ValueError("Se requiere una ruta absoluta local sin retrocesos.")
    if path.resolve(strict=True)!=path or not path.is_dir():
        raise ValueError("La carpeta no es canónica.")
    for part in (path,*path.parents):
        if part.is_symlink() or getattr(part,"is_junction",lambda:False)():
            raise ValueError("No se permiten enlaces en el directorio de trabajo.")
    return path


def check_boundary(root):
    if (not root.is_absolute() or ".." in root.parts or root.resolve(strict=True)!=root
            or ENGINE_HOME.is_relative_to(root) or root.is_relative_to(ENGINE_HOME/"web")
            ):
        raise ValueError("Ruta fuera del entorno permitido.")
    data=os.environ.get("CONTRAPUNTO_DATA")
    if data and Path(data).resolve()==root:
        raise ValueError("La carpeta privada del servicio no es un proyecto.")


def workspace(value):
    root=canonical_folder(value)
    check_boundary(root)
    if not local_desktop:
        base=canonical_folder(os.environ.get("ECONEXO2_PROJECT_ROOT","/projects"))
        if not root.is_relative_to(base):
            raise ValueError("Selecciona una carpeta dentro del directorio de proyectos configurado.")
        for part in root.relative_to(base).parts:
            rel(part)
    from settings_store import data_dir
    data=data_dir().resolve()
    if data.is_relative_to(root) or root.is_relative_to(data):
        raise ValueError("El proyecto y la configuración del servicio deben estar separados.")
    return root


def verify_assignment(db,rid,root):
    row=db.execute("SELECT root,identity FROM team_roots WHERE run_id=?",(rid,)).fetchone()
    if row and (row[0]!=str(root) or json.loads(row[1])!=directory_id(root)):
        raise ValueError("Ha cambiado la carpeta asignada al encargo.")


def rel(value):
    if not isinstance(value, str) or not value or len(value) > 400:
        raise ValueError("Ruta de proyecto no válida.")
    parts = value.split("/")
    if any(not p or p.startswith(".") or p.casefold() in HIDDEN or PRIVATE.match(p) or re.search(r"~[0-9]",p) or p.endswith((" ", "."))
           or re.search(r'[\\:\x00-\x1f*?"<>|]', p) or p.lower().endswith((".key", ".pem", ".p12", ".pfx"))
           or re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", p, re.I) for p in parts):
        raise ValueError("Ruta no permitida.")
    return str(PurePosixPath(*parts))

def target(root, name, parents=()):
    check_boundary(root)
    p = root
    for part in rel(name).split("/"):
        p = p / part
        if (p.is_symlink() or getattr(p, "is_junction", lambda: False)() or p.resolve() != p
                or not p.is_relative_to(root) or (p.exists() and p.stat().st_dev!=root.stat().st_dev)) :
            raise ValueError("Los enlaces no son archivos de proyecto editables.")
    if not p.parent.is_dir() and p.parent.relative_to(root).as_posix() not in parents:
        raise ValueError("La carpeta de destino no existe.")
    return p

def require(condition):
    if not condition:
        raise ValueError("Formato no permitido o cabecera binaria inválida.")


def pe_header(data):
    size = len(data)
    require(size >= 64)
    pos = unpack("<I", data, 60)[0]
    require(64 <= pos <= size - 24 and data[pos:pos+4] == b"PE\0\0")
    machine, count, _, _, _, length, flags = unpack("<HHIIIHH", data, pos+4)
    opt = pos + 24
    end = opt + length
    require(machine and 1 <= count <= 96 and flags & 2 and length >= 96 and end + count*40 <= size)
    magic = unpack("<H", data, opt)[0]
    require(magic in (0x10b, 0x20b))
    if machine in (0x14c, 0x1c0, 0x1c4, 0x8664, 0xaa64, 0x200):
        require((magic == 0x20b) == (machine in (0x8664, 0xaa64, 0x200)))
    base = 112 if magic == 0x20b else 96
    require(length >= base)
    dirs = unpack("<I", data, opt+base-4)[0]
    require(base + dirs*8 <= length)
    entry = unpack("<I", data, opt+16)[0]
    align, file_align = unpack("<II", data, opt+32)
    image, headers = unpack("<II", data, opt+56)
    require(align >= file_align > 0 and not file_align & (file_align-1)
            and not align & (align-1) and end+count*40 <= headers <= min(size,image)
            and headers % file_align == 0 and image % align == 0)
    spans = []
    virtual = []
    executable = False
    for i in range(count):
        offset = end + 40*i
        mem, addr, n, start = unpack("<IIII", data, offset+8)
        attrs = unpack("<I", data, offset+36)[0]
        require(addr % align == 0 and addr >= headers and addr + max(mem,n) <= image)
        if n:
            require(start >= headers and start % file_align == 0 and start+n <= size)
            require(all(start+n <= lo or start >= hi for lo,hi in spans))
            spans.append((start,start+n))
        require(all(addr+max(n,mem) <= lo or addr >= hi for lo,hi in virtual))
        virtual.append((addr,addr+max(n,mem)))
        if attrs & 0x20000000 and n and (not entry or addr <= entry < addr+n):
            executable = True
    require(executable)
    for i in range(dirs):
        addr,n = unpack("<II",data,opt+base+i*8)
        if n:
            require(addr and addr+n <= (size if i == 4 else image))
    return "PE"


def elf_header(data, name=""):
    require(len(data) >= 16 and data[4] in (1,2) and data[5] in (1,2) and data[6] == 1)
    wide = data[4] == 2
    order = "<" if data[5] == 1 else ">"
    header = struct.Struct(order + ("HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"))
    ph = struct.Struct(order + ("IIQQQQQQ" if wide else "IIIIIIII"))
    sh = struct.Struct(order + ("IIQQQQIIQQ" if wide else "IIIIIIIIII"))
    require(len(data) >= 16+header.size)
    kind,cpu,ver,entry,po,so,_,hs,ps,pn,ss,sn,strings = unpack(header,data,16)
    require(kind in (2,3) and entry and cpu and ver==1 and hs==16+header.size)
    require(not re.search(r"\.so(?:\.|$)",Path(name).name,re.I))
    dyn = struct.Struct(order + ("QQ" if wide else "II"))
    pie = interpreter = False
    require(pn and ps==ph.size and hs<=po and po+pn*ps<=len(data))
    require((not sn and not so and not strings) or
            (sn and ss==sh.size and so>=hs and so+sn*ss<=len(data) and strings<sn))
    executable = False
    for i in range(pn):
        fields = unpack(ph,data,po+i*ps)
        if wide:
            typ,flags,off,addr,_,n,mem,align = fields
        else:
            typ,off,addr,_,n,mem,flags,align = fields
        if typ == 0:
            continue
        require(off+n <= len(data))
        if typ == 1:
            require(n<=mem and (align in (0,1) or
                    (not align & (align-1) and (off-addr)%align == 0)))
            if flags & 1 and addr<=entry<addr+n:
                executable = True
        elif typ == 3:  # PT_INTERP
            require(n>1 and data[off+n-1]==0 and data[off]!=0)
            interpreter = True
        elif typ == 2:  # PT_DYNAMIC
            require(n and n % dyn.size == 0)
            for pos in range(off,off+n,dyn.size):
                tag,value = unpack(dyn,data,pos)
                if tag == 0:
                    break
                require(tag != 14)  # DT_SONAME
                if tag == 0x6ffffffb:  # DT_FLAGS_1
                    pie |= bool(value & 0x08000000)  # DF_1_PIE
            else:
                raise ValueError("Tabla dinámica ELF incompleta.")
    require(executable and (kind==2 or interpreter or pie))
    for i in range(sn):
        fields = unpack(sh,data,so+i*ss)
        if fields[1] not in (0,8):
            require(fields[4]+fields[5] <= len(data))
    return "ELF"


def classify(data, name=""):
    if data.startswith(b"MZ"):
        return pe_header(data)
    if data.startswith(b"\x7fELF"):
        return elf_header(data,name)
    require(not data.startswith((b"%PDF-", b"PK\x03\x04", b"GIF87a", b"GIF89a")))
    text = data.decode("utf-8")
    require(not any(ord(c)<32 and c not in "\t\r\n\f" or ord(c)==127 for c in text))
    return "text"


def raw(value):
    return value.encode("utf-8") if isinstance(value,str) else value


# References are internal only. NUL is forbidden in user-supplied text.
REF = "\0blocks:"
INLINE = 2*BLOCK
BOMS = ((codecs.BOM_UTF32_LE,"utf-32-le"),(codecs.BOM_UTF32_BE,"utf-32-be"),
        (codecs.BOM_UTF8,"utf-8"),(codecs.BOM_UTF16_LE,"utf-16-le"),
        (codecs.BOM_UTF16_BE,"utf-16-be"))


def reference(value):
    return isinstance(value,str) and value.startswith(REF)


class Window:
    """Bounded random access for structural binary checks."""
    def __init__(self,f,size):
        self.f,self.size=f,size

    def __len__(self):
        return self.size

    def __getitem__(self,index):
        if isinstance(index,int):
            return self[index:index+1][0]
        self.f.seek(index.start or 0)
        return self.f.read(index.stop-(index.start or 0))


def unpack(fmt,data,offset):
    spec=struct.Struct(fmt) if isinstance(fmt,str) else fmt
    if isinstance(data,Window):
        piece=data[offset:offset+spec.size]
        require(len(piece)==spec.size)
        return spec.unpack(piece)
    return spec.unpack_from(data,offset)


def chunks(value):
    if isinstance(value,Stream):
        yield from value.blocks()
    else:
        for i in range(0,len(value),BLOCK):
            yield raw(value[i:i+BLOCK])


def decoded(blocks,encoding="utf-8",bom=b""):
    decoder=codecs.getincrementaldecoder(encoding)("strict")
    pending=b""
    for part in blocks:
        if bom:
            require(part.startswith(bom))
            part=part[len(bom):]
            bom=b""
        text=decoder.decode(part)
        buf=decoder.getstate()[0]
        original=pending+part
        if text.encode(encoding)!=original[:len(original)-len(buf)]:
            raise ValueError("El texto no conserva sus bytes originales.")
        pending=buf
        if re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]",text):
            raise ValueError("Formato no permitido. Caracteres de control en el texto.")
        yield text
    tail=decoder.decode(b"",final=True)
    require(not bom and tail.encode(encoding)==pending)
    if tail:
        yield tail


class Stream:
    def __init__(self,source,kind,encoding,bom,size,sha):
        self.source,self.kind,self.encoding,self.bom=source,kind,encoding,bom
        self.size,self.sha=size,sha

    def blocks(self):
        h=hashlib.sha256()
        size=0
        for block in self.source():
            h.update(block)
            size+=len(block)
            yield block
        if size!=self.size or h.hexdigest()!=self.sha:
            raise ValueError("Los bytes del archivo han cambiado durante la operación.")

    def texts(self):
        require(self.kind=="text")
        return decoded(self.blocks(),self.encoding,self.bom)

    def __eq__(self,other):
        if isinstance(other,Stream):
            return self.sha==other.sha and self.size==other.size
        return isinstance(other,(str,bytes)) and not reference(other) and self.sha==digest(other)


def stream_info(source,kind="text",encoding="utf-8",bom=b""):
    h=hashlib.sha256()
    size=0
    def measured():
        nonlocal size
        for part in source():
            h.update(part)
            size+=len(part)
            yield part
    for _ in (decoded(measured(),encoding,bom) if kind=="text" else measured()):
        pass
    return Stream(source,kind,encoding,bom,size,h.hexdigest())


def blocks_from(f):
    f.seek(0)
    yield from iter(lambda:f.read(BLOCK),b"")


def inspect_stream(f,name,source):
    size=f.seek(0,2)
    f.seek(0)
    head=f.read(8)
    if head.startswith(b"MZ"):
        kind=pe_header(Window(f,size))
    elif head.startswith(b"\x7fELF"):
        kind=elf_header(Window(f,size),name)
    else:
        require(not head.startswith((b"%PDF-",b"PK\x03\x04",b"GIF87a",b"GIF89a")))
        bom,encoding=next(((b,c) for b,c in BOMS if head.startswith(b)),(b"","utf-8"))
        kind="text"
    info=stream_info(lambda:blocks_from(f),kind,encoding if kind=="text" else "",
                     bom if kind=="text" else b"")
    require(info.size==size)
    info.source=source
    return info


def read(root,name):
    p=target(root,name)
    try:
        meta=p.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1:
        raise ValueError("Se requiere un archivo normal sin enlaces.")
    def source():
        with target(root,name).open("rb") as f:
            current=os.fstat(f.fileno())
            require(os.path.samestat(meta,current) and current.st_nlink==1)
            yield from blocks_from(f)
    with p.open("rb") as f:
        require(os.path.samestat(meta,os.fstat(f.fileno())))
        if meta.st_size<=INLINE:
            data=f.read(INLINE+1)
            require(len(data)==meta.st_size)
            if not any(data.startswith(b) for b,_ in BOMS):
                return data.decode("utf-8") if classify(data,name)=="text" else data
        return inspect_stream(f,name,source)


def is_binary(value):
    return isinstance(value,bytes) or isinstance(value,Stream) and value.kind!="text"


def as_text(value):
    if isinstance(value,Stream):
        return value.texts()
    return iter((value or "",))


def text_page(value,offset=0,length=PAGE):
    if type(offset)!=int or offset<0:
        raise ValueError("Desplazamiento no válido.")
    start=0
    result=[]
    for piece in as_text(value):
        end=start+len(piece)
        if end>offset and start<offset+length:
            result.append(piece[max(0,offset-start):offset+length-start])
        start=end
    if offset>start:
        raise ValueError("Desplazamiento no válido.")
    return dict(text="".join(result),next=offset+length if start>offset+length else None)


def encode_edit(text,previous):
    encoding,bom="utf-8",b""
    if isinstance(previous,Stream):
        encoding,bom=previous.encoding,previous.bom
    if text.startswith("\ufeff") and not bom:
        raise ValueError("La marca de codificación se conserva automáticamente.")
    if not bom and len(text)<=INLINE//4:
        require(classify(raw(text))=="text")
        return text
    def source():
        if bom:
            yield bom
        for i in range(0,len(text),BLOCK//4):
            yield text[i:i+BLOCK//4].encode(encoding)
    result=stream_info(source,"text",encoding,bom)
    if result.size<=INLINE and not bom:
        require(classify(raw(text))=="text")
        return text
    require(not text.startswith(("MZ","\x7fELF","%PDF-","PK\x03\x04","GIF87a","GIF89a")))
    return result


def store_value(db,rid,value):
    if not isinstance(value,Stream):
        return value
    key=REF+json.dumps([rid,value.kind,value.encoding,value.bom.hex(),value.size,value.sha])
    if not db.execute("SELECT 1 FROM team_blocks WHERE token=? LIMIT 1",(key,)).fetchone():
        db.executemany("INSERT INTO team_blocks VALUES(?,?,?)",
                       ((key,i,block) for i,block in enumerate(value.blocks())))
    stored=resolve(db,key,rid)
    verify_equal(stored,value)
    return key


def resolve(db,value,owner=None):
    if not reference(value):
        return value
    if db is None:
        raise ValueError("Se necesita el diario de bloques para recuperar el archivo.")
    rid,kind,encoding,bom,size,sha=json.loads(value[len(REF):])
    if owner is not None and (type(rid) is not int or rid!=owner):
        raise ValueError("El contenido pertenece a otro encargo.")
    def source():
        for row in db.execute("SELECT data FROM team_blocks WHERE token=? ORDER BY part",(value,)):
            yield row[0]
    return Stream(source,kind,encoding,bytes.fromhex(bom),size,sha)


def verify_equal(left,right):
    # Compare independently of how the two sources split their blocks.
    def fixed(value):
        buf=bytearray()
        for block in chunks(value):
            buf.extend(block)
            while len(buf)>=BLOCK:
                yield bytes(buf[:BLOCK])
                del buf[:BLOCK]
        if buf:
            yield bytes(buf)
    for a,b in itertools.zip_longest(fixed(left),fixed(right)):
        if a!=b:
            raise ValueError("El contenido no coincide byte a byte.")


def verify_path(path,value):
    with path.open("rb") as f:
        for block in chunks(value):
            if f.read(len(block))!=block:
                raise ValueError("Verificación byte a byte fallida.")
        if f.read(1):
            raise ValueError("Datos sobrantes tras escribir.")


def digest(value):
    if reference(value):
        return json.loads(value[len(REF):])[-1]
    if isinstance(value,Stream):
        return value.sha
    if value is None:
        return "absent"
    h=hashlib.sha256()
    for part in chunks(value):
        h.update(part)
    return h.hexdigest()


def binary_summary(data):
    if isinstance(data,Stream):
        return dict(format=data.kind,size=data.size,sha=data.sha)
    return dict(format=classify(data), size=len(data), sha=digest(data))


def attachment_view(name, data):
    if isinstance(data,bytes):
        return dict(name=name,base64=base64.b64encode(data).decode("ascii"))
    return dict(name=name,content=data)


def page(value, offset=0):
    if type(offset) != int or not 0 <= offset <= len(value):
        raise ValueError("Desplazamiento no válido.")
    return dict(text=value[offset:offset+PAGE], next=offset+PAGE if offset+PAGE<len(value) else None)

def search_lines(value,q):
    prefix=tail=""
    found=cr=False
    n=1
    for part in as_text(value):
        if not part:
            continue
        if cr and part.startswith("\n"):
            part=part[1:]
        cr=part.endswith("\r")
        lines=part.replace("\r\n","\n").replace("\r","\n").split("\n")
        for i,line in enumerate(lines):
            if i:
                if found:
                    yield n,prefix
                prefix=tail=""
                found=False
                n+=1
            prefix+=line[:160-len(prefix)]
            found=found or q in tail+line
            tail=(tail+line)[-len(q):]
    if found:
        yield n,prefix


def paths(root):
    check_boundary(root)
    for directory, dirs, names in os.walk(root, followlinks=False):
        def allowed(s):
            try:
                p=Path(directory)/s
                rel(p.relative_to(root).as_posix())
                meta=p.lstat()
                return (meta.st_dev==root.stat().st_dev and (stat.S_ISDIR(meta.st_mode) or
                        (stat.S_ISREG(meta.st_mode) and meta.st_nlink==1))
                        and not p.is_symlink() and not getattr(p,"is_junction",lambda:False)()
                        and (os.name != "nt" or p.resolve() == p))
            except (OSError,ValueError):
                return False
        dirs[:] = sorted(s for s in dirs if allowed(s))
        for name in sorted(s for s in names if allowed(s)):
            yield (Path(directory)/name).relative_to(root).as_posix()

DIRECTORY = "\0mkdir"
DELETE = "\0delete"
MOVE = "\0rename:"


def removed(value):
    return isinstance(value, str) and (value == DELETE or value.startswith(MOVE))


def difference(name, old, new):
    if new == DIRECTORY:
        return "mkdir " + name
    if removed(new):
        return ("delete" if new == DELETE else "rename -> " + new[len(MOVE):]) + " SHA-256 " + digest(old)
    if reference(old) or reference(new) or isinstance(old,Stream) or isinstance(new,Stream):
        def identity(v):
            return json.loads(v[len(REF):])[-1] if reference(v) else digest(v)
        return name+" SHA-256 "+identity(old)+" -> "+identity(new)
    if isinstance(new, bytes):
        return json.dumps(binary_summary(new))
    return "\n".join(difflib.unified_diff((old or "").splitlines(),new.splitlines(),
                    fromfile="a/"+name if old is not None else "/dev/null",tofile="b/"+name,lineterm=""))


def sync_directory(directory):
    # Windows uses MOVEFILE_WRITE_THROUGH. It has no portable directory fsync.
    if os.name != "nt":
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class AtomicMoveUnsupported(OSError):
    """The filesystem cannot provide the requested rename semantics."""


def atomic_move(src, dst, overwrite=False):
    try:
        _rename(src,dst,overwrite)
    except OSError as exc:
        if (exc.errno in (errno.EINVAL,errno.ENOSYS,errno.EOPNOTSUPP,errno.EXDEV)
                or getattr(exc,"winerror",None) in (1,17,50,87)):
            raise AtomicMoveUnsupported(exc.errno,
                "No se puede garantizar el renombrado atómico. Operación rechazada.") from exc
        raise
    sync_directory(dst.parent)
    if src.parent != dst.parent:
        sync_directory(src.parent)


def _rename(src,dst,overwrite):
    if src.stat().st_dev != dst.parent.stat().st_dev:
        raise ValueError("El renombrado debe ser atómico.")
    if os.name == "nt":
        import ctypes
        move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        move.restype = ctypes.c_int
        if not move(str(src), str(dst), 8 | int(overwrite)):
            raise ctypes.WinError(ctypes.get_last_error())
    elif overwrite:
        os.replace(src, dst)
    else:
        import ctypes
        import sys
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            rename_exclusive = getattr(libc, "renamex_np", None)
            if rename_exclusive is None:
                raise OSError(errno.ENOSYS,"renamex_np")
            if rename_exclusive(os.fsencode(src),os.fsencode(dst),4):
                code=ctypes.get_errno()
                raise OSError(code,os.strerror(code))
            return
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            raise OSError(errno.ENOSYS,"renameat2")
        # Linux AT_FDCWD and RENAME_NOREPLACE. Never fall back to a copy.
        if rename(-100, os.fsencode(src), -100, os.fsencode(dst), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))


def replace_file(root, name, old, new, mode=None):
    p = target(root,name)
    if read(root,name) != old:
        raise ValueError("El archivo ha cambiado fuera del equipo: "+name)
    parent_identity=directory_id(p.parent)
    if new is None:
        if old is not None:
            require(target(root,name)==p and directory_id(p.parent)==parent_identity)
            p.unlink()
            sync_directory(p.parent)
        return
    if not isinstance(new,Stream):
        require((classify(raw(new),name) == "text") == isinstance(new,str))
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=p.parent,prefix=".econexo2-",delete=False) as f:
            created=os.fstat(f.fileno())
            tmp = Path(f.name)
            if old is not None:
                mode = stat.S_IMODE(p.stat().st_mode)
            if mode is not None:
                os.chmod(tmp,mode)
            for block in chunks(new):
                f.write(block)
            f.flush()
            os.fsync(f.fileno())
        verify_path(tmp,new)
        if read(root,name) != old:
            raise ValueError("El archivo ha cambiado fuera del equipo: "+name)
        require(target(root,name)==p and directory_id(p.parent)==parent_identity
                and not tmp.is_symlink() and tmp.stat().st_nlink==1 and os.path.samestat(tmp.stat(),created))
        atomic_move(tmp,p,overwrite=old is not None)
        verify_path(p,new)
    finally:
        if (tmp is not None and tmp.exists() and not tmp.is_symlink()
                and directory_id(tmp.parent)==parent_identity and os.path.samestat(tmp.stat(),created)):
            tmp.unlink()


def compile_batch(root, edits):
    by_path = {e["path"]: e for e in edits}
    require(len({os.path.normcase(name) for name in by_path}) == len(edits))
    parents = {e["path"] for e in edits if e["content"] == DIRECTORY}
    destinations = set()
    for e in edits:
        if not removed(e["content"]):
            continue
        require(e["original"] is not None)
        if e["content"] != DELETE:
            dest = e["content"][len(MOVE):]
            other = by_path.get(dest)
            require(dest not in destinations and other is not None and other["original"] is None
                    and other["content"] == e["original"] and not removed(other["content"]))
            if "job" in e.keys():
                require(e["job"] == other["job"])
            if isinstance(e["original"],Stream) and e["original"].kind=="ELF":
                require(not re.search(r"\.so(?:\.|$)",Path(dest).name,re.I))
            if isinstance(e["original"],bytes):
                classify(e["original"],e["path"])
                classify(e["original"],dest)
            destinations.add(dest)
    batch = []
    for e in edits:
        name, old, new = e["path"], e["original"], e["content"]
        target(root,name,parents)
        if name in destinations:
            continue
        if new == DIRECTORY:
            require(old is None)
            batch.append((name,None,DIRECTORY,None))
        elif removed(new):
            dest = None if new == DELETE else new[len(MOVE):]
            batch.append((name,old,None,dest))
        else:
            require(not is_binary(old) and
                    (isinstance(new,Stream) and new.kind=="text" or
                     isinstance(new,str) and classify(raw(new))=="text"))
            batch.append((name,old,new,None))
    return sorted(batch,key=lambda item: (item[2] != DIRECTORY,
                         item[0].count("/") if item[2] == DIRECTORY else 0,
                         item[2] is None and item[3] is None))


def directory_id(path):
    stat_result = path.stat()
    return [stat_result.st_dev, stat_result.st_ino]


def file_state(root, item, op=None, parents=()):
    name, old, new, dest = item
    path = target(root,name,parents)
    if new == DIRECTORY:
        if not path.exists():
            return "before"
        if path.is_dir() and op and op.get("identity") == directory_id(path):
            return "after"
        raise ValueError("La carpeta de destino ya existe o ha cambiado.")
    value = read(root,name) if path.parent.is_dir() else None
    if dest is not None:
        other = read(root,dest) if target(root,dest,parents).parent.is_dir() else None
        if value is None and other == old:
            return "after"
        if value == old and other is None:
            return "before"
    else:
        if value == new:
            return "after"
        if value == old:
            return "before"
    raise ValueError("El original ha cambiado. No se ha aplicado el lote: "+name)


def perform(root, item, reverse, mode):
    name, old, new, dest = item
    if new == DIRECTORY:
        directory = target(root,name)
        if reverse:
            directory.rmdir()  # Only a recorded, empty directory may be removed.
        else:
            directory.mkdir()
        sync_directory(directory.parent)
        return
    if dest is not None:
        src,dst = (dest,name) if reverse else (name,dest)
        if read(root,src) != old or read(root,dst) is not None:
            raise ValueError("El archivo ha cambiado fuera del equipo: "+src)
        atomic_move(target(root,src),target(root,dst))
    elif reverse and new is None:
        replace_file(root,name,None,old,mode)
    else:
        replace_file(root,name,new if reverse else old,old if reverse else new)
    require(file_state(root,item) == ("before" if reverse else "after"))


def manifest(root, edits):
    return digest(json.dumps([str(root),[[e["path"],digest(e["original"]),digest(e["content"]),
        type(e["content"]).__name__,e["job"] if "job" in e.keys() else "",
        *[v for v in (e["original"],e["content"]) if reference(v)]] for e in edits]]))


def apply_edits(root, edits, db=None, rid=None, legacy=False):
    """Durable intent references immutable originals and proposals in team_edits."""
    check_boundary(root)
    if db is not None:
        verify_assignment(db,rid,root)
    material = [dict(dict(e),original=resolve(db,e["original"],rid),content=resolve(db,e["content"],rid)) for e in edits]
    batch = compile_batch(root,material)
    parents = {item[0] for item in batch if item[2] == DIRECTORY}
    key = manifest(root,edits)
    saved = db.execute("SELECT manifest,phase,operations FROM file_intent WHERE run_id=?",(rid,)).fetchone() if db is not None else None
    if saved:
        if saved[0] != key:
            raise ValueError("El lote ha cambiado después de la revisión.")
        phase, journal = saved[1], json.loads(saved[2])
        require(phase in ("apply","rollback") and len(journal)==len(batch))
        for (name,old,new,dest),op in zip(batch,journal):
            require(op["path"]==name and op["to"]==dest and op["before"]==digest(old)
                    and op["after"]==digest(new) and op["state"] in ("pending","started","done"))
    else:
        phase, journal = "apply", []
        for item in batch:
            name,old,new,dest = item
            state = file_state(root,item,parents=parents)
            if state != "before" and not (legacy and new is not None and new != DIRECTORY):
                raise ValueError("El original ha cambiado. No se ha aplicado el lote: "+name)
            src = target(root,name,parents)
            if dest:
                parent = target(root,dest,parents).parent
                while parent != root and not parent.exists():
                    parent = parent.parent
                if src.stat().st_dev != parent.stat().st_dev:
                    raise ValueError("El renombrado debe ser atómico.")
            journal.append(dict(path=name,to=dest,before=digest(old),after=digest(new),
                                mode=stat.S_IMODE(src.stat().st_mode) if old is not None else None,
                                state="done" if state=="after" else "pending"))
    def persist():
        if db is not None:
            db.execute("INSERT OR REPLACE INTO file_intent VALUES(?,?,?,?)",
                       (rid,key,phase,json.dumps(journal)))
            db.commit()
    def rollback(reason=""):
        failures = []
        for item,op in reversed(list(zip(batch,journal))):
            if op["state"] == "pending":
                continue
            try:
                if file_state(root,item,op) == "after":
                    perform(root,item,True,op["mode"])
                elif item[2] == DIRECTORY and "temporary" in op:
                    require(re.fullmatch(r"\.econexo2-[0-9a-f]{32}",op["temporary"]))
                    tmp = target(root,item[0]).parent / op["temporary"]
                    if tmp.exists():
                        require(not tmp.is_symlink() and directory_id(tmp)==op.get("identity"))
                        tmp.rmdir()
                        sync_directory(tmp.parent)
            except (ValueError,OSError) as exc:
                # Preserve a third-party change but still undo independent entries.
                failures.append(exc)
                continue
            op["state"]="pending"
            persist()
        if failures:
            raise failures[0]
        if db is not None:
            db.execute("UPDATE runs SET phase='partial',error=? WHERE id=? AND phase='delivered'",((reason+" Se ha revertido el lote.").strip(),rid))
            db.execute("DELETE FROM file_intent WHERE run_id=?",(rid,))
            db.execute("DELETE FROM team_apply WHERE run_id=?",(rid,))
            db.commit()
    if phase == "rollback":
        rollback()
        raise ValueError("Se ha revertido el lote interrumpido.")
    persist()
    try:
        for item,op in zip(batch,journal):
            if db is not None:
                verify_assignment(db,rid,root)
            state = file_state(root,item,op)
            if state=="after" and op["state"] in ("started","done"):
                sync_directory(target(root,item[0]).parent)
                if item[3]:
                    sync_directory(target(root,item[3]).parent)
            elif state=="before" and op["state"] in ("pending","started"):
                op["state"]="started"
                persist()
                if item[2] == DIRECTORY:
                    path = target(root,item[0])
                    if "temporary" not in op:
                        op["temporary"] = ".econexo2-" + os.urandom(16).hex()
                        persist()
                    tmp = path.parent / op["temporary"]
                    require(re.fullmatch(r"\.econexo2-[0-9a-f]{32}",op["temporary"]) and not tmp.is_symlink())
                    if "identity" not in op:
                        tmp.mkdir()
                        op["identity"] = directory_id(tmp)
                        persist()
                    require(tmp.is_dir() and directory_id(tmp)==op["identity"] and not any(tmp.iterdir()))
                    atomic_move(tmp,path)
                else:
                    perform(root,item,False,op["mode"])
            else:
                raise ValueError("El archivo ha cambiado fuera del equipo: "+item[0])
            op["state"]="done"
            persist()
        for item,op in zip(batch,journal):
            require(file_state(root,item,op)=="after")
    except Exception as exc:
        phase="rollback"
        persist()
        rollback(str(exc) if isinstance(exc,AtomicMoveUnsupported) else "")
        raise


def delivery(db, rid, job):
    r=db.execute("SELECT spec,report,verdict,status FROM team_jobs WHERE run_id=? AND job=?",(rid,job)).fetchone()
    if not r or r["status"]!="done":
        raise ValueError("Entrega no disponible.")
    edits=db.execute("SELECT path,original,content FROM team_edits WHERE run_id=? AND job=? ORDER BY path",(rid,job))
    checks=db.execute("SELECT payload FROM team_checks WHERE run_id=? AND job=?",(rid,job)).fetchone()
    return dict(check=json.loads(checks[0]) if checks else None,job=job,slot=json.loads(r["spec"])["slot"],report=r["report"],verdict=r["verdict"],
                changes=[dict(path=e["path"],before=digest(e["original"]),after=digest(e["content"]),
                              diff=difference(e["path"],e["original"],e["content"])) for e in edits])

def base64_parts(encoded):
    for pos in range(0,len(encoded),BLOCK):
        part=encoded[pos:pos+BLOCK]
        require(pos+BLOCK>=len(encoded) or "=" not in part)
        yield base64.b64decode(part,validate=True)


def validate_attachments(documents):
    limits=eco_limits.inputs()
    remaining=limits["bytes"]
    if not isinstance(documents, (list, tuple)) or len(documents) > limits["count"]:
        raise ValueError("Demasiados documentos adjuntos para los recursos disponibles.")
    names = set()
    checked = []
    for document in documents:
        require(isinstance(document,dict))
        name = document.get("name")
        require(isinstance(name,str) and 1<=len(name)<=255 and
                not any(c in "/\\:" or ord(c)<32 or ord(c)==127 for c in name))
        if name.casefold() in names:
            raise ValueError(f"Hay dos adjuntos con el nombre {name}.")
        names.add(name.casefold())
        if "base64" in document:
            encoded = document["base64"]
            require("content" not in document and isinstance(encoded,(str,Stream)))
            if isinstance(encoded,Stream):
                require(encoded.kind in ("PE","ELF"))
                content=encoded
            elif len(encoded)>INLINE:
                with tempfile.TemporaryFile(dir=Path(__file__).parent) as file:
                    for part in base64_parts(encoded):
                        file.write(part)
                    content=inspect_stream(file,name,lambda encoded=encoded:base64_parts(encoded))
                    require(content.kind in ("PE","ELF"))
            else:
                content=base64.b64decode(encoded,validate=True)
                require(classify(content,name) in ("PE","ELF"))
        else:
            content = document.get("content")
            require(isinstance(content,(str,Stream)) and name.lower().endswith((".md",".txt")))
            if isinstance(content,Stream):
                require(content.kind=="text" and content.encoding=="utf-8")
            elif len(content)>INLINE//4:
                require(not content.startswith(("MZ","\x7fELF","%PDF-","PK\x03\x04","GIF87a","GIF89a")))
                def source(text=content):
                    for i in range(0,len(text),BLOCK//4):
                        yield text[i:i+BLOCK//4].encode("utf-8")
                content=stream_info(source)
            else:
                require(classify(raw(content)) == "text")
        remaining -= content.size if isinstance(content,Stream) else len(raw(content))
        if remaining < 0:
            raise ValueError("Los adjuntos superan el espacio o memoria disponibles.")
        checked.append(dict(name=name,content=content))
    return checked


def operations(db, rid, root, spec, args, stop=None):
    check_boundary(root)
    verify_assignment(db,rid,root)
    if not isinstance(args,dict) or not isinstance(args.get("op"),str):
        raise ValueError("Solicitud de herramienta no válida.")
    op=args.get("op")
    if op in ("write","delete","rename","mkdir"):
        owned=spec.get("files")
        if db.execute("SELECT 1 FROM team_roots WHERE run_id=?",(rid,)).fetchone():
            grant=db.execute("SELECT spec FROM team_jobs WHERE run_id=? AND job=?",(rid,spec.get("id"))).fetchone()
            approved=json.loads(grant[0]) if grant else {}
            if (approved.get("kind")!="work" or approved.get("files")!=owned
                    or approved.get("slot")!=spec.get("slot") or approved.get("id")!=spec.get("id")):
                raise ValueError("La tarea no tiene una asignación de escritura válida.")
        if (spec.get("kind")!="work" or not isinstance(owned,list)
                or rel(args.get("path")) not in owned
                or (op=="rename" and rel(args.get("to")) not in owned)):
            raise ValueError("Operación fuera de los permisos del plan aprobado.")
    visible=set(spec["after"])|set(spec.get("visible",[]))|{spec["id"]}
    rows={e["path"]:e for e in db.execute("SELECT * FROM team_edits WHERE run_id=?",(rid,)) if e["job"] in visible}
    parents = {p for p,e in rows.items() if e["content"]==DIRECTORY}
    def view(p):
        if p in parents:
            raise ValueError("La ruta es una carpeta.")
        if p in rows:
            return None if removed(rows[p]["content"]) else resolve(db,rows[p]["content"],rid)
        if not target(root,p,parents).parent.is_dir():
            return None
        return read(root,p)
    if op == "attachment":
        name = args.get("name")
        if not isinstance(name, str):
            raise ValueError("Indica el nombre del adjunto.")
        offset = args.get("offset",0)
        if type(offset)!=int or offset<0 or offset>=2**63-1:
            raise ValueError("Desplazamiento no válido.")
        row=db.execute("SELECT content FROM team_attachments WHERE run_id=? AND name=?",(rid,name)).fetchone()
        if row is None:
            raise ValueError("Ese documento no está adjunto al encargo.")
        value=resolve(db,row[0],rid)
        if is_binary(value):
            return binary_summary(value)
        return text_page(value,offset)
    if op=="check":
        from team_checks import run, approved_suites
        allowed=approved_suites(spec)
        suite=args.get("suite",allowed[0] if len(allowed)==1 else None)
        if suite not in allowed or stop is None:raise ValueError("Selecciona una prueba del plan aprobado.")
        existing=db.execute("SELECT payload FROM team_checks WHERE run_id=? AND job=?",(rid,spec["id"])).fetchone()
        records=json.loads(existing[0]).get("suites",{}) if existing else {}
        if suite not in records:
            records[suite]=run(root,{p:resolve(db,e["content"],rid) for p,e in rows.items()},stop,suite)
            envelope=dict(records[suite],suites=records,passed=all(i["passed"] for i in records.values()))
            db.execute("INSERT OR REPLACE INTO team_checks VALUES(?,?,?)",(rid,spec["id"],json.dumps(envelope)))
        return records[suite]
    if op in ("list","search"):
        names=sorted((set(paths(root))|rows.keys())-{p for p,e in rows.items() if removed(e["content"])})
        if op=="list":
            return page("\n".join(names),args.get("offset",0))
        q=args.get("text")
        if not isinstance(q,str) or not 1<=len(q)<=200:
            raise ValueError("Texto de búsqueda no válido.")
        hits=[];consumed=0
        start=args.get("start",0)
        if type(start)!=int or not 0<=start<=len(names):
            raise ValueError("Posición de búsqueda no válida.")
        for i,p in enumerate(names[start:],start):
            try:
                data=view(p)
            except (OSError,ValueError):
                continue
            if is_binary(data):continue
            consumed+=data.size if isinstance(data,Stream) else len(data or "")
            for n,line in search_lines(data,q):
                hits.append(f"{p}:{n} {line}")
                if len(hits)>=35:
                    return dict(matches=hits,next_file=i+1,truncated_file=p)
            if consumed>1_500_000:
                return dict(matches=hits,next_file=i+1)
        return dict(matches=hits,next_file=None)
    if op=="delivery":
        job=args.get("id")
        if "revision" in args:
            n=args["revision"]
            if type(n)!=int or n<1 or job not in {spec["id"],*spec["after"]}:raise ValueError("Versión no accesible.")
            row=db.execute("SELECT snapshot FROM team_history WHERE run_id=? AND job=? AND revision=?",(rid,job,n)).fetchone()
            if not row:raise ValueError("Versión de entrega no disponible.")
            return page(row[0],args.get("offset",0))
        if job not in spec["after"]:
            raise ValueError("La entrega no forma parte de este encargo.")
        return page(json.dumps(delivery(db,rid,job),ensure_ascii=False),args.get("offset",0))
    p=rel(args.get("path"))
    if op=="mkdir":
        if (spec["kind"]!="work" or p not in spec["files"] or p in rows
                or target(root,p,parents).exists()):
            raise ValueError("Operación fuera de los permisos del plan aprobado.")
        db.execute("DELETE FROM team_checks WHERE run_id=? AND job=?",(rid,spec["id"]))
        db.execute("INSERT INTO team_edits VALUES(?,?,?,?,?)",(rid,spec["id"],p,None,DIRECTORY))
        return dict(path=p,staged=True)
    data=view(p)
    if op=="read":
        if is_binary(data):return binary_summary(data)
        return dict(sha=digest(data),**text_page(data,args.get("offset",0)))
    writable = spec["kind"] == "work" and p in spec["files"]
    if op in ("delete","rename") and writable:
        if p in rows or data is None or args.get("expected") != digest(data):
            raise ValueError("Lee la versión actual antes de escribir.")
        marker = DELETE
        if op == "rename":
            dest = rel(args.get("to"))
            if dest not in spec["files"] or dest in rows or target(root,dest,parents).exists():
                raise ValueError("Operación fuera de los permisos del plan aprobado.")
            if target(root,dest,parents).parent.is_dir() and target(root,p).stat().st_dev != target(root,dest).parent.stat().st_dev:
                raise ValueError("El renombrado debe ser atómico.")
            if isinstance(data,bytes):
                classify(data,dest)
            if isinstance(data,Stream) and data.kind=="ELF":
                require(not re.search(r"\.so(?:\.|$)",Path(dest).name,re.I))
            marker = MOVE + dest
        db.execute("DELETE FROM team_checks WHERE run_id=? AND job=?", (rid,spec["id"]))
        data=store_value(db,rid,data)
        db.execute("INSERT INTO team_edits VALUES (?,?,?,?,?)",(rid,spec["id"],p,data,marker))
        if op == "rename":
            db.execute("INSERT INTO team_edits VALUES (?,?,?,?,?)",(rid,spec["id"],dest,None,data))
        return dict(path=p,sha=digest(marker),staged=True)
    if op=="write" and writable:
        if p in rows and (rows[p]["job"]!=spec["id"] or removed(rows[p]["content"]) or any(e["content"]==MOVE+p for e in rows.values())):
            raise ValueError("Operación fuera de los permisos del plan aprobado.")
        new=args.get("content")
        if not isinstance(new,str) or "\0" in new:
            raise ValueError("Contenido de archivo no válido.")
        require(not is_binary(data))
        new=encode_edit(new,data)
        if args.get("expected")!=digest(data):
            raise ValueError("Lee la versión actual antes de escribir.")
        if digest(new)==digest(data):
            raise ValueError("El contenido no cambia.")
        db.execute("DELETE FROM team_checks WHERE run_id=? AND job=?",(rid,spec["id"]))
        sha=digest(new)
        new=store_value(db,rid,new)
        if p not in rows:
            data=store_value(db,rid,data)
            db.execute("INSERT INTO team_edits VALUES (?,?,?,?,?)",(rid,spec["id"],p,data,new))
        else:
            db.execute("UPDATE team_edits SET content=? WHERE run_id=? AND job=? AND path=?",(new,rid,spec["id"],p))
        return dict(path=p,sha=sha,staged=True)
    raise ValueError("Operación fuera de los permisos del plan aprobado.")
