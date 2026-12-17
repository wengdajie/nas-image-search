import argparse
import os
from pathlib import Path
from .encoder import Encoder, fetch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['fetch','build','serve','benchmark'])
    parser.add_argument('--model-dir',type=Path,default=Path('/models'))
    parser.add_argument('--index',type=Path,default=Path('/index'))
    parser.add_argument('--source',type=Path,default=Path('/previews'))
    parser.add_argument('--manifest',type=Path,default=os.getenv('VISUAL_MANIFEST') or None)
    parser.add_argument('--precision',choices=['fp32','int8'],default=os.getenv('VISUAL_PRECISION','fp32'))
    parser.add_argument('--device',choices=['cpu','cuda','dml'],default=os.getenv('VISUAL_DEVICE','cpu'))
    parser.add_argument('--product',action='store_true',default=os.getenv('VISUAL_PRODUCT')=='1',
                        help='Enable phone face rectification and texture matching')
    parser.add_argument('--detail',action='store_true',default=os.getenv('VISUAL_DETAIL')=='1',
                        help='Use a second index for close-up matches')
    parser.add_argument('--batch',type=int,default=8)
    parser.add_argument('--pairs',type=Path,help='Private JSON mapping of photo IDs to design IDs')
    parser.add_argument('--samples',type=int,default=100)
    parser.add_argument('--seed',type=int,default=143)
    args = parser.parse_args()
    if args.action=='fetch':
        fetch(args.model_dir,args.precision)
        return
    encoder = Encoder(args.model_dir,args.precision,args.device)
    print('Provider',encoder.provider,flush=True)
    if args.action=='build':
        from .index import encode_folder
        if not 1 <= args.batch <= 64:
            parser.error('Batch must be 1 to 64')
        print(encode_folder(args.source,args.index,encoder,args.batch,manifest=args.manifest,product=args.product))
        if args.detail:
            print(encode_folder(args.source,args.index,encoder,args.batch,detail=True,manifest=args.manifest))
    elif args.action=='serve':
        from waitress import serve
        from .index import Catalog
        from .service import create_app
        app = create_app(encoder,Catalog(args.index,encoder,detail=args.detail,product=args.product),os.environ.get('VISUAL_TOKEN',''))
        serve(app, host=os.getenv('VISUAL_HOST','127.0.0.1'),port=8671,threads=3,max_request_body_size=4194304)
    elif args.pairs:
        from .benchmark import paired
        paired(args.source,args.index,encoder,args.pairs,detail=args.detail)
    else:
        from .benchmark import benchmark
        benchmark(args.source,args.index,encoder,args.samples,args.seed,detail=args.detail,product=args.product)


if __name__=='__main__':
    main()
