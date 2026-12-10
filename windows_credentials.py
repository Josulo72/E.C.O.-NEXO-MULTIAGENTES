"""Protect local provider credentials using the signed-in Windows user's DPAPI key."""

import base64
import ctypes
from ctypes import wintypes


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def transform(value, protect):
    source = ctypes.create_string_buffer(value)
    incoming = Blob(len(value), ctypes.cast(source, ctypes.c_void_p))
    outgoing = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    api = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not api(
        ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)
    ):
        raise ValueError(
            "Windows no pudo proteger o recuperar la credencial de este usuario."
        )
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(outgoing.data))


class WindowsCipher:
    def encrypt(self, value):
        return base64.b64encode(transform(value, True))

    def decrypt(self, value):
        return transform(base64.b64decode(value, validate=True), False)
