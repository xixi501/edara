"""Standalone official semantic metrics worker for an isolated Python environment.

Only standard-library modules load before scoring. No framework, model API or
generation workspace is required by this worker.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
from pathlib import Path

MODEL = 'microsoft/deberta-xlarge-mnli'


class OfficialSemanticScorer:
    def __init__(self):
        import evaluate
        from bert_score import BERTScorer
        self.bert = BERTScorer(model_type=MODEL, device='cpu')
        self.rouge, self.bleu = evaluate.load('rouge'), evaluate.load('bleu')
        self.configuration = {'model':MODEL, 'bert_hash':self.bert.hash, 'device':'cpu',
            'model_revision':getattr(self.bert._model.config, '_commit_hash', None),
            'versions':{name:importlib.metadata.version(name) for name in
                ('bert-score','torch','transformers','evaluate','rouge-score','datasets','numpy')},
            'rouge_module_hash':self.rouge._hash, 'bleu_module_hash':self.bleu._hash}

    def score(self, hypothesis, abstract):
        p, r, f = self.bert.score([hypothesis], [abstract])
        return {'bert_score':{'precision':p[0].item(), 'recall':r[0].item(), 'f1':f[0].item()},
            'rouge_score':self.rouge.compute(predictions=[hypothesis], references=[abstract]),
            'bleu_score':self.bleu.compute(predictions=[hypothesis], references=[abstract])}


def score_cases(cases, scorer=None):
    results = []
    for case in cases:
        row = {'case_id':case['case_id'], 'export_sha256':case['export_sha256']}
        if not (case['status'] in {'qualified', 'available'} or case.get('arm') == 'direct' and case['status'] == 'generated'):
            row['status'] = 'missing_generation'
        else:
            # Dependency/model-loading failure is a batch setup failure, not an
            # invalid scientific score; it can be retried without model API cost.
            if scorer is None:
                scorer = OfficialSemanticScorer()
            try:
                scores = scorer.score(case['hypotheses'][0], case['target_abstract'])
                if (set(scores['bert_score']) != {'precision','recall','f1'} or
                        not all(math.isfinite(v) and -1 <= v <= 1 for v in scores['bert_score'].values())):
                    raise ValueError('BERTScore is outside its finite range')
                row.update(status='valid', **scores)
            except Exception as error:
                row.update(status='invalid', error_type=type(error).__name__, error=str(error))
        results.append(row)
    return {'configuration':getattr(scorer, 'configuration', {}), 'cases':results}


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    request = json.loads(raw)
    if request['model'] != MODEL or request['reference'] != 'published_target_abstract':
        raise ValueError('Unexpected semantic metric protocol')
    result = {'input_sha256':hashlib.sha256(raw).hexdigest(), **score_cases(request['cases'])}
    # The parent freezes the verified result; never overwrite another worker.
    with args.output.open('x') as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False)


if __name__ == '__main__':
    main()
