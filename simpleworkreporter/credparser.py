'''
credparser

Hard fork of na-parse/credparser (https://github.com/na-parse/credparser),
reduced to the pieces simpleWorkReporter uses. Not kept in sync with upstream.

Obfuscation, not security: credential strings keep secrets out of plain-text
config, but anyone holding the master seed and signer can decode them.

Credential strings are keyed by:
  - master seed: 1024 random bytes at ~/.credparser/master.seed, created on
    first encode (dir 0700, file 0600). Losing or changing it invalidates
    every existing credential string.
  - signer: the OS username (getpass.getuser()) unless overridden.

SALT_LEN, MIN_HASH_ROUNDS and MAX_HASH_ROUNDS are part of the string format;
changing them invalidates every existing credential string.
'''
import base64
import getpass
import hashlib
import logging
import os
import secrets
import stat
from pathlib import Path

_logger = logging.getLogger(__name__)

DEFAULT_SEED_FILE = Path().home() / '.credparser/master.seed'
SALT_LEN = 12
MAX_HASH_ROUNDS = 24
MIN_HASH_ROUNDS = 3


# =============================================================================
# Errors
# =============================================================================
class credparserError(Exception):
    '''Generic credparserError exception class'''

class CryptError(credparserError):
    '''Cryptography related problems'''

class UsageError(credparserError):
    '''Invalid credparser usage'''

class InitFailure(credparserError):
    '''Initialization of credparser failed'''

class DecodeFailure(credparserError):
    '''Credential string decoding failure'''

class EncodeFailure(credparserError):
    '''Encoding failure -- serious and requires an issue'''

class ConfigError(credparserError):
    '''Configuration load failure'''

class InvalidDataType(credparserError):
    '''Username and Password must be ascii compatible str'''
    def __init__(self):
        super().__init__('Username and password values must be ascii compatible text')


# =============================================================================
# Master seed
# =============================================================================
def _load_seed(seed_path: Path, allow_init: bool) -> bytes:
    '''Read the master seed, creating it first if missing and allow_init is set.'''
    seed_path = Path(seed_path)
    try:
        if not seed_path.exists():
            if not allow_init:
                raise InitFailure(
                    f'Unable to initialize, master seed file not found: {seed_path}'
                )
            _create_seed(seed_path)
        with open(seed_path, 'rb') as f:
            return f.read()
    except InitFailure:
        raise
    except Exception as e:
        raise InitFailure(f'Failed to load master seed {seed_path}: {e}')


def _create_seed(seed_path: Path) -> None:
    '''Create the seed directory (0700) and a new random seed file (0600).'''
    _logger.warning(f'Initializing new master seed: {seed_path}')
    seed_dir = seed_path.parent
    os.makedirs(seed_dir, mode=0o700, exist_ok=True)
    if stat.S_IMODE(os.stat(seed_dir).st_mode) != 0o700:
        os.chmod(seed_dir, 0o700)

    old_umask = os.umask(0o077)
    try:
        with open(seed_path, 'xb') as f:
            f.write(secrets.token_bytes(1024))
    finally:
        os.umask(old_umask)
    if stat.S_IMODE(os.stat(seed_path).st_mode) != 0o600:
        os.chmod(seed_path, 0o600)


# =============================================================================
# Encode / decode
# =============================================================================
def _binflip(invalue: int) -> int:
    '''Reverse the bit order inside a byte.'''
    return int('{:08b}'.format(invalue)[::-1], 2)


def _nacl(length: int) -> str:
    '''Generate a salt from config-file-friendly characters.'''
    grains = (
        '0123456789'
        'abcdefghijklmnopqrstuvwxyz'
        'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    )
    return ''.join(secrets.choice(grains) for _ in range(length))


def _generate_key(master_seed: bytes, salt: str, signer: str) -> bytes:
    '''XOR the seed with a salt+signer pattern, then hash a salt-derived number of rounds.'''
    salt_bytes = str(salt).encode('ascii')
    signer_bytes = str(signer).encode('ascii')

    pattern = salt_bytes + signer_bytes
    pattern = (pattern * ((len(master_seed) // len(pattern)) + 1))[:len(master_seed)]
    result = bytes(a ^ b for a, b in zip(master_seed, pattern))

    salt_int = sum(ord(c) for c in salt)
    hash_rounds = salt_int % MAX_HASH_ROUNDS
    if hash_rounds <= MIN_HASH_ROUNDS:
        hash_rounds = MIN_HASH_ROUNDS

    for _ in range(hash_rounds):
        result = hashlib.sha512(result + salt_bytes + signer_bytes).digest()
    return result


def _key_filter(data: bytes, key: bytes) -> bytes:
    '''XOR the data against the key.'''
    extended_key = (key * ((len(data) // len(key)) + 1))[:len(data)]
    return bytes(a ^ b for a, b in zip(data, extended_key))


def _encode(username: str, password: str, signer: str, seed_path: Path) -> str:
    '''Encode a username/password pair into a credential string.'''
    master_seed = _load_seed(seed_path, allow_init=True)
    if not isinstance(username, str) or not isinstance(password, str):
        raise InvalidDataType()

    try:
        if signer is None:
            signer = getpass.getuser()
        salt = _nacl(SALT_LEN)
        key = _generate_key(master_seed, salt, signer)

        username_bytes = username.encode('ascii')
        message = (
            salt.encode('ascii')
            + bytes([len(username_bytes)])
            + username_bytes
            + password.encode('ascii')
        )
        cipher = _key_filter(bytes(_binflip(b) for b in message), key)
        return salt + base64.b64encode(cipher).decode('ascii')
    except Exception as e:
        raise EncodeFailure(f'Unexpected issue while encoding credentials: {e}') from None


def _decode(credential_string: str, signer: str, seed_path: Path) -> tuple[str, str]:
    '''Decode a credential string into a (username, password) pair.'''
    master_seed = _load_seed(seed_path, allow_init=False)
    invalid = 'Invalid credential string, unable to decode'

    try:
        if signer is None:
            signer = getpass.getuser()
        salt = credential_string[:SALT_LEN]
        cipher = base64.b64decode(credential_string[SALT_LEN:])
        key = _generate_key(master_seed, salt, signer)
        message = bytes(_binflip(b) for b in _key_filter(cipher, key))

        # Wrong seed/signer yields garbage bytes: salt mismatch or non-ASCII
        if salt.encode('ascii') != message[:SALT_LEN]:
            raise DecodeFailure(invalid)
        username_end = SALT_LEN + 1 + message[SALT_LEN]
        username = message[SALT_LEN + 1:username_end].decode('ascii')
        password = message[username_end:].decode('ascii')
        return username, password
    except DecodeFailure:
        raise
    except UnicodeDecodeError:
        raise DecodeFailure(invalid) from None
    except Exception as e:
        raise DecodeFailure(
            f'Unable to decode the supplied credential string, '
            f'string, master_seed, or incorrect signer. \n--\n{e}'
        ) from None


# =============================================================================
# CredParser
# =============================================================================
class CredParser():
    '''
    Credential parser for encoding/decoding username/password pairs.

    Args:
        username (str, optional): Username for credential pair
        password (str, optional): Password for credential pair
        credentials (str, optional): Pre-encoded credential string
        signer (str, optional): Custom signer, defaults to OS username
        seed_path (Path, optional): Alternative master.seed file location

    Raises:
        UsageError: Invalid parameter combinations
        DecodeFailure: Malformed credential string
        InitFailure: Master seed missing (decode) or cannot be created (encode)

    Examples:
        >>> parser = CredParser(username='user', password='pass')
        >>> parser = CredParser(credentials='encoded_string')
        >>> parser = CredParser()  # Initialize empty
    '''
    def __init__(self,
        username: str = None,
        password: str = None,
        credentials: str = None,
        signer: str = None,
        seed_path: Path = None
    ):
        if (username is None) != (password is None):
            raise UsageError('username and password must be either set or None')
        if (username or password) and credentials:
            raise UsageError('Cannot set username and password with a credential string')

        if username is not None:
            if not username.isascii():
                raise UsageError('username must contain only ASCII characters')
            if len(username) > 255:
                raise UsageError('username must be 255 characters or less')
        if password is not None and not password.isascii():
            raise UsageError('password must contain only ASCII characters')

        self.signer = signer
        self.seed_path = Path(seed_path) if seed_path is not None else DEFAULT_SEED_FILE
        self._credentials = credentials

        if username is not None:
            self._credentials = _encode(username, password, self.signer, self.seed_path)
        if self._credentials:
            self._decode()

    def __repr__(self):
        if self._credentials is None:
            details = '<uninitialized>'
        else:
            details = (
                f'credentials=\'{self.credentials}\', '
                f'username=\'{self.username}\', '
                f'password={"*"*len(self.password)}, '
                f'signer={self.signer!r}, '
                f'seed_path={str(self.seed_path)}'
            )
        return f'CredParser({details})'

    def __str__(self):
        return self.__repr__()

    def _decode(self) -> tuple[str, str]:
        '''Decode the loaded credential string.'''
        return _decode(self._credentials, self.signer, self.seed_path)

    @property
    def credentials(self) -> str:
        '''Encoded credential string, or None if uninitialized.'''
        return self._credentials

    @property
    def username(self) -> str:
        '''Decoded username, or None if no credentials loaded.'''
        return None if self._credentials is None else self._decode()[0]

    @property
    def password(self) -> str:
        '''Decoded password, or None if no credentials loaded.'''
        return None if self._credentials is None else self._decode()[1]

    def load(self, credentials: str) -> None:
        '''Load and validate a pre-encoded credential string.'''
        self._credentials = credentials
        self._decode()

    def reset(self, username: str, password: str, signer: str = None) -> None:
        '''Reinitialize with a new username/password pair.'''
        self.__init__(
            username=username,
            password=password,
            signer=signer,
            seed_path=self.seed_path
        )
