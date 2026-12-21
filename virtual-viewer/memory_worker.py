#!/usr/bin/env python3
"""Run a model adapter with Linux-enforced capture-only file access.

Landlock restricts filesystem reads to an exported memory bundle, installed
runtime libraries, adapter code and explicit model assets. Seccomp blocks
network access and cross-process reads. No original slide mount is allowed.
Unsupported kernels fail closed. The operator's administrative shell is outside
this worker boundary; it must not be used for specimen reads during an agent task.
"""
import argparse
import ctypes
import json
import os
import platform
import runpy
import sys
from pathlib import Path


def restrict(read_paths,write_paths,initialize=None):
    if platform.system()!='Linux' or platform.machine() not in ('x86_64','aarch64'):
        raise RuntimeError('Memory workers require Linux Landlock and seccomp')
    libc=ctypes.CDLL(None,use_errno=True)
    def check(result):
        if result<0:raise OSError(ctypes.get_errno(),os.strerror(ctypes.get_errno()))
        return result
    abi=check(libc.syscall(444,0,0,1))
    class Ruleset(ctypes.Structure):_fields_=[('handled_access_fs',ctypes.c_uint64)]
    class PathRule(ctypes.Structure):
        _pack_=1
        _fields_=[('allowed_access',ctypes.c_uint64),('parent_fd',ctypes.c_int32)]
    handled=(1<<13)-1
    if abi>=2:handled|=1<<13
    if abi>=3:handled|=1<<14
    ruleset=Ruleset(handled);fd=check(libc.syscall(444,ctypes.byref(ruleset),ctypes.sizeof(ruleset),0))
    try:
        for writable,paths in ((False,read_paths),(True,write_paths)):
            for path in paths:
                path=Path(path).resolve()
                if not path.exists():continue
                flags=handled if writable else (1<<0)|(1<<2)|(1<<3)
                if not path.is_dir():flags&=(1<<0)|(1<<1)|(1<<2)|(1<<14)
                pfd=os.open(path,os.O_PATH|os.O_CLOEXEC)
                try:
                    rule=PathRule(flags,pfd);check(libc.syscall(445,fd,1,ctypes.byref(rule),0))
                finally:os.close(pfd)
        check(libc.prctl(38,1,0,0,0)) # PR_SET_NO_NEW_PRIVS
        check(libc.syscall(446,fd,0))
    finally:os.close(fd)
    # Trusted GPU initialization may need local driver IPC. It runs after the
    # filesystem boundary, before adapter code. Threads inherit Landlock; the
    # synchronized seccomp filter below then seals every thread's network access.
    if initialize:initialize()
    # Deny sockets and cross-process/namespace escape mechanisms. Existing model
    # code may still use ordinary subprocesses; descendants inherit restrictions.
    if platform.machine()=='x86_64':
        arch=0xc000003e
        denied=[41,42,101,155,165,166,175,176,246,272,298,300,303,304,308,310,311,321,323,425,426,427,438]
    else:
        arch=0xc00000b7
        denied=[198,203,117,41,40,39,105,106,104,97,241,219,264,265,268,270,271,280,282,425,426,427,438]
    class Filter(ctypes.Structure):_fields_=[('code',ctypes.c_ushort),('jt',ctypes.c_ubyte),('jf',ctypes.c_ubyte),('k',ctypes.c_uint)]
    class Program(ctypes.Structure):_fields_=[('len',ctypes.c_ushort),('filter',ctypes.POINTER(Filter))]
    instructions=[(0x20,0,0,4),(0x15,1,0,arch),(0x06,0,0,0x80000000),(0x20,0,0,0)]
    if platform.machine()=='x86_64':instructions += [(0x35,0,1,0x40000000),(0x06,0,0,0x80000000)]
    for number in denied:instructions += [(0x15,0,1,number),(0x06,0,0,0x00050000|13)]
    instructions.append((0x06,0,0,0x7fff0000))
    filters=(Filter*len(instructions))(*(Filter(*row) for row in instructions))
    program=Program(len(filters),filters)
    # SECCOMP_SET_MODE_FILTER + TSYNC applies to any GPU runtime helper threads.
    result=check(libc.syscall(317 if platform.machine()=='x86_64' else 277,1,1,ctypes.byref(program)))
    if result!=0:raise RuntimeError('Could not synchronize worker syscall restrictions')
    return abi


def method_preflight(method_run, adapter, stage='experiment'):
    """Fail before reading captures or starting a model; use the live registry."""
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
    from pathology_method_gate import check, DEFAULT_REGISTRY, read, receipt, need, filehash, require_task_intake
    require_task_intake(read(method_run/'method_plan.frozen.json')['plan'],method_run)
    decision={**check(method_run,DEFAULT_REGISTRY),'stage':stage}
    frozen=read(method_run/'method_plan.frozen.json')
    declared=receipt(method_run,frozen['plan'].get('inference_adapter'))
    need(filehash(adapter)==filehash(declared),'Adapter differs from the frozen method plan')
    return decision,frozen['plan']['source_digest']


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--method-run',type=Path,required=True,help='Frozen run plan.')
    parser.add_argument('--method-stage',choices=['experiment','release'],default='experiment',
                        help='Record the intended stage. Final output is checked separately.')
    parser.add_argument('--adapter',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--model-asset',type=Path,action='append',default=[])
    parser.add_argument('--model-root',type=Path,action='append',default=[],
                        help='Explicit read-only model-code or model-data directory.')
    parser.add_argument('--cuda',action='store_true',help='Initialize the allocated GPU inside the filesystem boundary before sealing driver IPC')
    parser.add_argument('args',nargs=argparse.REMAINDER)
    args=parser.parse_args();bundle=args.bundle.resolve();adapter=args.adapter.resolve();output=args.output.resolve()
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
    from pathology_memory import verify_bundle,sha,safe
    method_decision,method_source=method_preflight(args.method_run.resolve(),adapter,args.method_stage)
    from pathology_method_gate import read as read_evidence, receipt as evidence_file
    frozen=read_evidence(args.method_run.resolve()/'method_plan.frozen.json')
    model=evidence_file(args.method_run.resolve(),frozen['plan'].get('inference_model'))
    # Prototype-based endpoints keep their learned prototype tensor in a NumPy
    # archive.  It is still an explicit, hash-bound trained weight artifact;
    # accepting this narrow format avoids routing such endpoints around the
    # isolated worker.
    if model.suffix not in ('.pth','.pt','.bin','.ckpt','.safetensors','.npz'):
        raise ValueError('Inference model must be an explicit trained weight artifact')
    model_sha=sha(model)
    receipt=verify_bundle(bundle/'receipt.json')
    if receipt.get('slide_sha256')!=method_source:raise ValueError('Memory source differs from the frozen method plan')
    if not adapter.is_file() or adapter.suffix!='.py':raise ValueError('Adapter must be a Python file')
    if output.exists():raise ValueError('Use a new output directory')
    # Individual assets stay file-scoped. Explicit model roots support package
    # imports while remaining separate from the memory bundle and output tree.
    assets=[]
    for path in args.model_asset:
        path=path.resolve(strict=True)
        if not path.is_file() or path.suffix not in ('.pth','.pt','.bin','.ckpt','.safetensors','.npz','.json','.yaml','.py'):
            raise ValueError('Model assets must be explicit weight/config/code files')
        assets.append(path)
    if model not in assets:
        raise ValueError('Frozen inference model must be an explicit --model-asset')
    if not (bundle/'receipt.json').is_relative_to(args.method_run.resolve()):
        raise ValueError('Memory bundle must be retained inside the method run')
    model_roots=[]
    for path in args.model_root:
        path=path.resolve(strict=True)
        if not path.is_dir():
            raise ValueError('Model roots must be explicit directories')
        if any(candidate.is_relative_to(path) for candidate in (bundle, output, adapter)):
            raise ValueError('Model roots must not contain the memory bundle, output, or adapter')
        model_roots.append(path)
    output.mkdir(parents=True);scratch=output/'tmp';scratch.mkdir()
    # Grant only verified receipt members, never arbitrary files in its directory.
    members=[bundle/'receipt.json']
    receipts=[receipt]
    if receipt.get('kind')=='tile_bag':
        receipts=[]
        for tile in receipt['tiles']:
            member=safe(bundle,tile['receipt_file']);members.append(member)
            receipts.append(json.loads(member.read_text()))
    for record in receipts:
        members.append(safe(bundle,record['input_file']))
        members.extend(safe(bundle,c['image_file']) for c in record['captures'])
    if Path(sys.prefix)==Path('/') or Path(sys.base_prefix)==Path('/'):
        raise RuntimeError('Runtime prefix cannot be the filesystem root')
    # Read access to the freshly created output directory is required only to
    # hash and bind this worker's own products after successful inference.
    # It does not grant access to sibling runs or arbitrary source assets.
    read=[*members,adapter,*assets,*model_roots,output,Path(sys.prefix),Path(sys.base_prefix),Path(sys.executable).resolve(),
          Path('/usr/lib'),Path('/usr/lib64'),Path('/lib'),Path('/lib64'),Path('/usr/local/lib'),
          Path('/etc/ld.so.cache'),Path('/etc/localtime'),Path('/proc/cpuinfo'),Path('/proc/meminfo'),
          Path('/proc')/str(os.getpid()),Path('/proc/driver/nvidia'),Path('/sys/devices'),Path('/sys/bus/pci'),Path('/sys/module/nvidia')]
    devices=[p for p in Path('/dev').glob('nvidia*')]+[Path('/dev/null'),Path('/dev/zero'),Path('/dev/urandom'),Path('/dev/random')]
    # Do not inherit application credentials. CUDA allocation is the only task-specific variable retained.
    device=os.environ.get('CUDA_VISIBLE_DEVICES','')
    os.environ.clear();os.environ.update(PATH='/usr/bin:/bin',TMPDIR=str(scratch),XDG_CACHE_HOME=str(scratch),PYTHONDONTWRITEBYTECODE='1',CUDA_VISIBLE_DEVICES=device)
    os.chdir(output)
    adapter_sha=sha(adapter);receipt_sha=sha(bundle/'receipt.json')
    # Imports may resolve explicit code assets, but Landlock denies sibling files.
    sys.path[:0]=list(dict.fromkeys([*(str(p) for p in model_roots),
                                     *(str(p.parent) for p in [adapter,*assets])]))
    def initialize_cuda():
        if not device:raise ValueError('CUDA_VISIBLE_DEVICES must identify the allocated GPU')
        import torch
        torch.ones(1,device='cuda').sum().item()
    abi=restrict(read, [output,*devices],initialize_cuda if args.cuda else None)
    record={'isolation':'landlock+seccomp','landlock_abi':abi,'memory_receipt_sha256':receipt_sha,
            'adapter_sha256':adapter_sha,'method_gate':method_decision,'network_access':False,'cuda_initialized':args.cuda,'completed':False,
            'source_digest':method_source,'inference_model_sha256':model_sha,
            'input_receipt':{'path':str((bundle/'receipt.json').relative_to(args.method_run.resolve())), 'sha256':receipt_sha},
            'output_files':{}}
    print(json.dumps(record),flush=True)
    args.args=args.args[1:] if args.args[:1]==['--'] else args.args
    input_file=bundle/('receipt.json' if receipt.get('kind')=='tile_bag' else receipt['input_file'])
    sys.argv=[str(adapter),'--memory-input',str(input_file),'--memory-receipt',str(bundle/'receipt.json'),'--output',str(output),*args.args]
    try:
        try:runpy.run_path(str(adapter),run_name='__main__')
        except SystemExit as exc:
            if exc.code not in (None,0):raise
        # Bind adapter products only after successful execution.
        for path in output.rglob('*'):
            if path.is_symlink():raise ValueError('Worker outputs cannot be symlinks')
            if path.is_file() and not path.is_relative_to(scratch) and path.name!='memory_worker.json':
                record['output_files'][path.relative_to(output).as_posix()]=sha(path)
        record['completed']=True
    finally:
        (output/'memory_worker.json').write_text(json.dumps(record,indent=2)+'\n')


if __name__=='__main__':main()
