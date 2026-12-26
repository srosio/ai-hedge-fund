"""Encrypt public-runner reports so neither raw data nor AI text enters logs."""
import base64
import json
import os
from pathlib import Path
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from .engine import MAX_REPORT

AAD=b"aihf-market-research:v1"

def seal(report:dict, public_path:Path)->str:
    public=serialization.load_pem_public_key(public_path.read_bytes())
    if not isinstance(public,rsa.RSAPublicKey) or public.key_size<2048:
        raise ValueError("Invalid report recipient")
    body=json.dumps(report,allow_nan=False,separators=(",",":")).encode()
    if len(body)>MAX_REPORT:
        raise ValueError("Report too large")
    key=AESGCM.generate_key(bit_length=256)
    nonce=os.urandom(12)
    cipher=AESGCM(key).encrypt(nonce,body,AAD)
    wrapped=public.encrypt(key,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=AAD))
    return base64.urlsafe_b64encode(len(wrapped).to_bytes(2,"big")+wrapped+nonce+cipher).decode()

def unseal(value:str, private_path:Path)->dict:
    if len(value)>64_000:
        raise ValueError("Invalid sealed report length")
    private=serialization.load_pem_private_key(private_path.read_bytes(),password=None)
    if not isinstance(private,rsa.RSAPrivateKey):
        raise ValueError("Invalid recipient")
    buf=base64.urlsafe_b64decode(value)
    n=int.from_bytes(buf[:2],"big")
    if n!=private.key_size//8 or len(buf)<=n+30:
        raise ValueError("Invalid envelope")
    key=private.decrypt(buf[2:2+n],padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=AAD))
    payload=AESGCM(key).decrypt(buf[2+n:14+n],buf[14+n:],AAD)
    return json.loads(payload)
