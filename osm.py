from collections import defaultdict
import struct
import zlib


MAX_BLOCK = 32 * 1024 * 1024


def varint(data, position):
    value = shift = 0
    while position < len(data) and shift < 70:
        byte = data[position]
        position += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, position
        shift += 7
    raise ValueError("Invalid OSM protobuf integer.")


def fields(data):
    position = 0
    while position < len(data):
        tag, position = varint(data, position)
        number, wire = tag >> 3, tag & 7
        if wire == 0:
            value, position = varint(data, position)
        elif wire == 2:
            length, position = varint(data, position)
            end = position + length
            if end > len(data):
                raise ValueError("Truncated OSM protobuf field.")
            value, position = data[position:end], end
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            value, position = data[position:position+size], position+size
        else:
            raise ValueError("Unsupported OSM protobuf field.")
        yield number, value


def grouped(data):
    result = defaultdict(list)
    for number, value in fields(data):
        result[number].append(value)
    return result


def scalar(data, key, default=None):
    return data[key][0] if data.get(key) else default


def packed(values):
    for value in values:
        if isinstance(value, int):
            yield value
            continue
        position = 0
        while position < len(value):
            number, position = varint(value, position)
            yield number


def signed(value):
    return (value >> 1) ^ -(value & 1)


def int64(value):
    return value - (1 << 64) if value >= 1 << 63 else value


def deltas(values):
    total = 0
    for value in packed(values):
        total += signed(value)
        yield total


def exact(file, size):
    payload = file.read(size)
    if len(payload) != size:
        raise ValueError("Truncated OSM extract.")
    return payload


def blocks(path):
    header_seen = False
    with open(path, "rb") as file:
        while prefix := file.read(4):
            if len(prefix) != 4:
                raise ValueError("Truncated PBF header.")
            size = struct.unpack(">I", prefix)[0]
            if not 0 < size <= 64 * 1024:
                raise ValueError("Not a raw OSM PBF file.")
            header = grouped(exact(file, size))
            blob_size = scalar(header, 3, 0)
            if not 0 < blob_size <= MAX_BLOCK:
                raise ValueError("Invalid OSM block size.")
            blob = grouped(exact(file, blob_size))
            kind = scalar(header, 1)
            if kind not in (b"OSMHeader", b"OSMData"):
                raise ValueError("Unsupported OSM block type.")
            if 1 in blob:
                data = scalar(blob, 1)
            elif 3 in blob:
                raw_size = scalar(blob, 2, 0)
                if not 0 < raw_size <= MAX_BLOCK:
                    raise ValueError("Invalid decompressed OSM block size.")
                decoder = zlib.decompressobj()
                data = decoder.decompress(scalar(blob, 3), raw_size + 1)
                if len(data) != raw_size or not decoder.eof:
                    raise ValueError("Damaged compressed OSM block.")
            else:
                raise ValueError("Unsupported OSM compression (raw/zlib required).")
            if kind == b"OSMHeader":
                required = grouped(data).get(4, [])
                if any(feature not in (b"OsmSchema-V0.6", b"DenseNodes", b"LocationsOnWays") for feature in required):
                    raise ValueError("Unsupported OSM extract features.")
                header_seen = True
            elif header_seen:
                yield grouped(data)
            else:
                raise ValueError("OSM extract has no file header.")
    if not header_seen:
        raise ValueError("Empty OSM extract.")


def tags(keys, values, strings):
    return {strings[k]: strings[v] for k,v in zip(packed(keys),packed(values))}


def dense_tags(values, strings):
    iterator = iter(packed(values))
    while True:
        result = {}
        for key in iterator:
            if key == 0:
                break
            result[strings[key]] = strings[next(iterator)]
        else:
            return
        yield result


def objects(path, kind):
    for block in blocks(path):
        strings = [v.decode("utf-8") for n,v in fields(scalar(block,1)) if n == 1]
        granularity = scalar(block,17,100)
        offset_lat = int64(scalar(block,19,0))
        offset_lon = int64(scalar(block,20,0))
        for payload in block[2]:
            for number, value in fields(payload):
                if kind == "ways" and number == 3:
                    way = grouped(value)
                    yield scalar(way,1), tags(way[2],way[3],strings), list(deltas(way[8]))
                elif kind == "nodes" and number == 1:
                    node = grouped(value)
                    lat = (offset_lat + granularity*signed(scalar(node,8))) * 1e-9
                    lon = (offset_lon + granularity*signed(scalar(node,9))) * 1e-9
                    yield signed(scalar(node,1)),lat,lon,tags(node[2],node[3],strings)
                elif kind == "nodes" and number == 2:
                    dense = grouped(value)
                    attributes = dense_tags(dense[10],strings)
                    for identity,lat,lon in zip(deltas(dense[1]),deltas(dense[8]),deltas(dense[9])):
                        yield identity,(offset_lat+granularity*lat)*1e-9,(offset_lon+granularity*lon)*1e-9,next(attributes,{})
