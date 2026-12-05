import unittest
from types import SimpleNamespace as Obj

from gametoblend.unity import one_bone_vertex_weights


class RigidSkinEncodingTests(unittest.TestCase):
    def test_exact_scalar_index_encoding(self):
        self.assertEqual(one_bone_vertex_weights(*self.source()), [(1.,), (1.,), (1.,)])

    def test_absent_or_competing_storage_is_not_guessed(self):
        for mutation in (
            lambda mesh, d: setattr(d, 'm_BoneIndices', [(0, 1), (1, 0), (0, 2)]),
            lambda mesh, d: setattr(d, 'm_BoneIndices', [(0,), (1,)]),
            lambda mesh, d: setattr(d, 'm_BoneIndices', [(0.5,), (1,), (2,)]),
            lambda mesh, d: setattr(mesh.m_VertexData.m_Channels[12], 'dimension', 1),
            lambda mesh, d: setattr(mesh.m_VertexData.m_Channels[13], 'dimension', 2),
            lambda mesh, d: setattr(mesh.m_VertexData.m_Channels[13], 'format', 0),
            lambda mesh, d: setattr(mesh.m_CompressedMesh.m_Weights, 'm_NumItems', 1),
            lambda mesh, d: setattr(mesh.m_CompressedMesh.m_BoneIndices, 'm_NumItems', 1),
            lambda mesh, d: setattr(mesh, 'm_Skin', [1]),
            lambda mesh, d: setattr(mesh.m_VariableBoneCountWeights, 'm_Data', [1]),
        ):
            mesh, decoder, count = self.source()
            mutation(mesh, decoder)
            self.assertIsNone(one_bone_vertex_weights(mesh, decoder, count))

    def test_explicit_weights_are_preserved(self):
        mesh, decoder, count = self.source()
        decoder.m_BoneWeights = [(0.5,), (1.,), (0.75,)]
        self.assertIs(one_bone_vertex_weights(mesh, decoder, count), decoder.m_BoneWeights)

    @staticmethod
    def source():
        channels = [Obj(dimension=0, format=0) for _ in range(14)]
        channels[13] = Obj(dimension=1, format=10)
        mesh = Obj(m_VertexData=Obj(m_Channels=channels, m_VertexCount=3, m_DataSize=b'\x00' * 12),
                   m_Skin=None, m_VariableBoneCountWeights=Obj(m_Data=[]),
                   m_CompressedMesh=Obj(m_Weights=Obj(m_NumItems=0), m_BoneIndices=Obj(m_NumItems=0)))
        return mesh, Obj(version=(2019, 4), m_BoneWeights=None, m_BoneIndices=[(0,), (1,), (2,)]), 3
