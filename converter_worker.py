#!/usr/bin/env python3
import sys
import re
import struct
import xml.etree.ElementTree as ET


def fmt(v):
    try:
        return f"{float(v):.9g}"
    except Exception:
        return "0"


def vec(text, n):
    if not text:
        return [0.0] * n
    vals = re.findall(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", text)
    out = [float(x) for x in vals[:n]]
    return out + [0.0] * (n - len(out))


class BinaryReader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def remaining(self):
        return len(self.data) - self.pos

    def read(self, n):
        if self.pos + n > len(self.data):
            raise ValueError(f"Unexpected end of CMF at offset {self.pos} (wanted {n} bytes)")
        out = self.data[self.pos:self.pos+n]
        self.pos += n
        return out

    def u32(self):
        return struct.unpack('<I', self.read(4))[0]

    def i32(self):
        return struct.unpack('<i', self.read(4))[0]

    def f32(self):
        return struct.unpack('<f', self.read(4))[0]


def parse_xmf_xml(path):
    root = ET.parse(path).getroot()
    mesh = root.find('.//MESH')
    if mesh is None:
        raise ValueError('No <MESH> element found in XML XMF')
    result = []
    for sm in mesh.findall('./SUBMESH'):
        vertices = []
        for v in sm.findall('./VERTEX'):
            influences = []
            for inf in v.findall('./INFLUENCE'):
                influences.append({
                    'bone': int(inf.attrib.get('ID', '0')),
                    'weight': vec(inf.text, 1)[0],
                })
            vertices.append({
                'pos': vec(v.findtext('POS'), 3),
                'norm': vec(v.findtext('NORM'), 3),
                'uv': vec(v.findtext('TEXCOORD'), 2),
                'influences': influences,
            })
        faces = []
        for face in sm.findall('./FACE'):
            nums = re.findall(r'-?\d+', face.attrib.get('VERTEXID', ''))
            if len(nums) < 3:
                nums = re.findall(r'-?\d+', face.text or '')
            if len(nums) >= 3:
                faces.append([int(nums[0]), int(nums[1]), int(nums[2])])
        result.append({'vertices': vertices, 'faces': faces, 'material': int(sm.attrib.get('MATERIAL', 0))})
    if not result:
        raise ValueError('XMF contains no SUBMESH elements')
    return result


def parse_cmf(path):
    with open(path, 'rb') as f:
        data = f.read()

    r = BinaryReader(data)
    magic = r.read(4)
    if magic != b'CMF\x00':
        raise ValueError(f'Not a Cal3D CMF file (magic={magic!r})')

    version = r.u32()
    submesh_count = r.u32()
    if submesh_count > 10000:
        raise ValueError(f'Invalid CMF submesh count: {submesh_count}')

    result = []
    for si in range(submesh_count):
        material = r.i32()
        vertex_count = r.u32()
        face_count = r.u32()
        lod_steps = r.u32()
        spring_count = r.u32()
        tex_count = r.u32()
        morph_count = r.u32() if version >= 911 else 0

        if vertex_count > 10_000_000 or face_count > 10_000_000:
            raise ValueError(f'Invalid CMF counts in submesh {si}: vertices={vertex_count}, faces={face_count}')
        if tex_count > 64:
            raise ValueError(f'Invalid CMF texture-coordinate count: {tex_count}')

        vertices = []
        for _ in range(vertex_count):
            pos = [r.f32(), r.f32(), r.f32()]
            norm = [r.f32(), r.f32(), r.f32()]
            # Cal3D/IMVU version 911+ stores RGB vertex colour as 3 floats.
            if version >= 911:
                r.f32(); r.f32(); r.f32()
            r.i32()  # collapse id
            r.i32()  # face collapse count
            uvs = []
            for _ in range(tex_count):
                uvs.append([r.f32(), r.f32()])
            influence_count = r.u32()
            if influence_count > 256:
                raise ValueError(f'Invalid influence count: {influence_count}')
            influences = []
            for _ in range(influence_count):
                influences.append({'bone': r.u32(), 'weight': r.f32()})
            if spring_count > 0:
                r.f32()  # physical/cloth weight
            vertices.append({
                'pos': pos,
                'norm': norm,
                'uv': uvs[0] if uvs else [0.0, 0.0],
                'uvs': uvs,
                'influences': influences,
            })

        for _ in range(spring_count):
            r.u32()
            r.u32()
            r.f32()
            r.f32()

        if version >= 911:
            # Cal3D 911+ morph targets occur after springs and before faces.
            for _ in range(morph_count):
                name_len = r.u32()
                r.read(name_len)
                blend_vertex_count = r.u32()
                for _ in range(blend_vertex_count):
                    r.u32()  # vertex id
                    r.read(12)  # position
                    r.read(12)  # normal
                    for _ in range(tex_count):
                        r.read(8)

        faces = []
        for _ in range(face_count):
            faces.append([r.u32(), r.u32(), r.u32()])

        result.append({
            'vertices': vertices,
            'faces': faces,
            'material': material,
            'version': version,
        })

    if not result:
        raise ValueError('CMF contains no submeshes')
    return result


def parse_xmf(path):
    with open(path, 'rb') as f:
        head = f.read(4)
    if head == b'CMF\x00':
        return parse_cmf(path)
    return parse_xmf_xml(path)


def make_fbx(submeshes):
    next_id = 100000
    objects = []
    connections = []

    def newid():
        nonlocal next_id
        next_id += 1
        return next_id

    for si, sm in enumerate(submeshes):
        if not sm['vertices'] or not sm['faces']:
            continue
        name = f'IMVU_SubMesh_{si}'
        gid, mid, matid = newid(), newid(), newid()
        verts = sm['vertices']
        faces = sm['faces']
        positions = [x for v in verts for x in v['pos']]
        indices, normals, uvs = [], [], []
        for face in faces:
            for i in face:
                if i < 0 or i >= len(verts):
                    raise ValueError(f'Face in submesh {si} references invalid vertex {i}')
            indices += [face[0], face[1], -face[2]-1]
            for i in face:
                normals += verts[i]['norm']
                u = verts[i]['uv']
                uvs += [u[0], 1.0-u[1]]

        geo = f'''    Geometry: {gid}, "Geometry::{name}", "Mesh" {{
        GeometryVersion: 124
        Vertices: *{len(positions)} {{
            a: {','.join(fmt(x) for x in positions)}
        }}
        PolygonVertexIndex: *{len(indices)} {{
            a: {','.join(map(str, indices))}
        }}
        LayerElementNormal: 0 {{
            Version: 102
            Name: ""
            MappingInformationType: "ByPolygonVertex"
            ReferenceInformationType: "Direct"
            Normals: *{len(normals)} {{
                a: {','.join(fmt(x) for x in normals)}
            }}
        }}
        LayerElementUV: 0 {{
            Version: 101
            Name: "UVChannel_1"
            MappingInformationType: "ByPolygonVertex"
            ReferenceInformationType: "Direct"
            UV: *{len(uvs)} {{
                a: {','.join(fmt(x) for x in uvs)}
            }}
        }}
    }}'''
        model = f'''    Model: {mid}, "Model::{name}", "Mesh" {{
        Version: 232
        Properties70: {{
            P: "InheritType", "enum", "", "",1
        }}
    }}'''
        material = f'''    Material: {matid}, "Material::{name}_Material", "" {{
        Version: 102
        ShadingModel: "phong"
        MultiLayer: 0
        Properties70: {{
            P: "DiffuseColor", "Color", "", "A",0.8,0.8,0.8
            P: "AmbientColor", "Color", "", "A",0.2,0.2,0.2
            P: "SpecularColor", "Color", "", "A",0.1,0.1,0.1
            P: "Shininess", "double", "Number", "",20
        }}
    }}'''
        objects += [('Geometry', geo), ('Model', model), ('Material', material)]
        connections += [f'    C: "OO", {gid}, {mid}', f'    C: "OO", {matid}, {mid}']

    if not objects:
        raise ValueError('No usable geometry found in XMF/CMF')

    counts = {}
    for typ, _ in objects:
        counts[typ] = counts.get(typ, 0) + 1
    lines = [
        '; FBX 7.4.0 project file',
        '; Generated by IMVU Product Extractor native Cal3D converter', '',
        'FBXHeaderExtension:  {', '    FBXHeaderVersion: 1003', '    FBXVersion: 7400',
        '    Creator: "IMVU Product Extractor"', '}', '',
        'GlobalSettings:  {', '    Version: 1000', '    Properties70:  {',
        '        P: "UpAxis", "int", "Integer", "",1',
        '        P: "UpAxisSign", "int", "Integer", "",1',
        '        P: "FrontAxis", "int", "Integer", "",2',
        '        P: "FrontAxisSign", "int", "Integer", "",1',
        '        P: "CoordAxis", "int", "Integer", "",0',
        '        P: "CoordAxisSign", "int", "Integer", "",1',
        '        P: "UnitScaleFactor", "double", "Number", "",1',
        '    }', '}', '',
        'Documents:  {', '    Count: 1', '    Document: 100000, "Scene", "Scene" {',
        '        ActiveAnimStackName: ""', '    }', '}', '',
        'Definitions:  {', f'    Count: {len(objects)+1}'
    ]
    for typ, count in counts.items():
        lines += [f'    ObjectType: "{typ}" {{', f'        Count: {count}', '    }']
    lines += ['}', '', 'Objects:  {']
    for _, body in objects:
        lines.append(body)
    lines += ['}', '', 'Connections:  {'] + connections + ['}', '']
    return '\n'.join(lines)


def main():
    if len(sys.argv) < 3:
        print('Usage: converter_worker.py <input.xmf> <output.fbx>', file=sys.stderr)
        return 1
    try:
        data = parse_xmf(sys.argv[1])
        with open(sys.argv[2], 'w', encoding='utf-8', newline='\n') as f:
            f.write(make_fbx(data))
        print('Conversion successful', file=sys.stderr)
        return 0
    except ET.ParseError as e:
        print(f'Invalid XMF XML: {e}', file=sys.stderr)
        return 1
    except Exception as e:
        print(f'Conversion failed: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
