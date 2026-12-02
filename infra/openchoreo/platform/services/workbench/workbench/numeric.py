"""Shared float32 boundary validation for pgvector and sklearn."""
import math
import struct

FLOAT32_MAX = 3.4028234663852886e38


def embedding_vector(values, dimension):
    if not isinstance(values, list) or len(values) != dimension:
        raise ValueError('Invalid embedding dimension')
    vector = []
    for value in values:
        if type(value) not in (int, float):
            raise ValueError('Embedding components must be numbers')
        value = float(value)
        if not math.isfinite(value) or abs(value) > FLOAT32_MAX:
            raise ValueError('Embedding component exceeds float32')
        vector.append(struct.unpack('f', struct.pack('f', value))[0])
    norm = math.hypot(*vector)
    if not math.isfinite(norm) or norm == 0:
        raise ValueError('Embedding has zero or nonfinite float32 norm')
    # Cosine similarity is scale-invariant; unit vectors also prevent float32
    # overflow in the database's dot products for large representable components.
    return [struct.unpack('f', struct.pack('f', value / norm))[0] for value in vector]
