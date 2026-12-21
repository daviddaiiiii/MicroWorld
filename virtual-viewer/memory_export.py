#!/usr/bin/env python3
"""Server-local capture-only model inputs. Never extracts pixels from originals."""
import argparse
import json
from pathlib import Path
from memory import AgentMemory
from store import Store


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',required=True,type=Path)
    parser.add_argument('--slide-id',required=True)
    parser.add_argument('--bounds',type=int,nargs=4)
    parser.add_argument('--mpp',type=float,nargs=2,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--tile-size',type=int,help='Export a tile bag instead of one ROI')
    args=parser.parse_args();store=Store(args.data_dir);memory=AgentMemory(store)
    meta=store.meta(args.slide_id);bounds=args.bounds or [0,0,meta['width'],meta['height']]
    if args.tile_size:
        receipt=memory.export_bag(args.slide_id,bounds,args.mpp,args.output,args.tile_size)
    else:receipt=memory.export(args.slide_id,bounds,args.mpp,args.output)
    print(json.dumps({'slide_sha256':receipt['slide_sha256'],'session_id':receipt['session_id'],
                      'bounds_level0':bounds,'tile_count':len(receipt.get('tiles',[])) or 1}))


if __name__=='__main__':main()
