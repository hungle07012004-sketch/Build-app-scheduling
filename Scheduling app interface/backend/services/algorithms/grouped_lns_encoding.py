"""Immutable permutations without a byte-sized job-index limit."""
import hashlib
import json


def pack(values):
    values=tuple(int(i) for i in values)
    return bytes(values) if len(values)<=255 else values


def gene_digest(values):
    values=pack(values)
    # Preserve legacy candidate hashes and screening ties for <=255 jobs.
    encoded=values if isinstance(values,bytes) else b'permutation-v1:'+json.dumps(values,separators=(',',':')).encode('ascii')
    return hashlib.sha256(encoded).hexdigest()
