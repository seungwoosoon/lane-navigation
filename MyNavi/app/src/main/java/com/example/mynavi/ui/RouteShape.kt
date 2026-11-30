package com.example.mynavi.ui

import kotlin.math.PI
import kotlin.math.acos
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin

/**
 * 지도에 그릴 경로선 모양.
 *
 * 카카오 경로는 유턴할 때 갈 때와 올 때 같은 도로 중심선 좌표를 그대로 되짚는다.
 * 그대로 그리면 두 선이 겹쳐 유턴이 직진처럼 보이므로, 유턴이 있는 경로는
 * - 유턴 지점마다 구간을 나누고 (구간마다 다른 색으로 그린다)
 * - 각 구간을 진행 방향 오른쪽(실제로 달리는 차로 쪽)으로 offsetM 만큼 옮긴 뒤
 * - 유턴 지점을 반원으로 이어 U자가 보이게 한다.
 * 유턴이 없으면 원래 경로를 그대로 한 구간으로 돌려준다.
 */
object RouteShape {

    data class Pos(val lat: Double, val lng: Double)

    /** 진행 방향이 이 각도 이상 뒤집히면 유턴으로 본다 */
    private const val UTURN_MIN_DEG = 150.0

    /** 유턴 한 번으로 볼 경로 길이 한도 (유턴 지점에 짧은 연결 구간이 끼어 있어도 하나로 본다) */
    private const val UTURN_MAX_SPAN_M = 30.0

    /** 이보다 가까운 연속 점은 같은 점으로 본다 (카카오 경로는 유턴 지점 좌표가 두 번 들어 있다) */
    private const val SAME_POINT_M = 0.5

    private const val ARC_STEPS = 12

    /**
     * @param offsetM 유턴 경로에서 선을 진행 방향 오른쪽으로 옮길 거리(m)
     * @return 그릴 구간들. 유턴이 없으면 원래 경로 하나, 있으면 [유턴 전 + 반원, 유턴 후, ...]
     */
    fun pieces(path: List<Pos>, offsetM: Double): List<List<Pos>> {
        if (path.size < 3) return listOf(path)

        // 첫 점 기준 평면 좌표(m, x = 동쪽, y = 북쪽)로 바꿔 계산한다
        val lat0 = path[0].lat
        val lng0 = path[0].lng
        val mPerLat = 111_132.0
        val mPerLng = 111_320.0 * cos(Math.toRadians(lat0))
        fun toV(p: Pos) = V((p.lng - lng0) * mPerLng, (p.lat - lat0) * mPerLat)
        fun toPos(v: V) = Pos(lat0 + v.y / mPerLat, lng0 + v.x / mPerLng)

        val pts = ArrayList<V>()
        for (p in path) {
            val v = toV(p)
            if (pts.isEmpty() || (v - pts.last()).len() > SAME_POINT_M) pts.add(v)
        }
        if (pts.size < 3) return listOf(path)

        val turns = findUturns(pts)
        if (turns.isEmpty()) return listOf(path)

        val result = ArrayList<List<Pos>>()
        var start = 0
        for ((i, j) in turns) {
            val before = offset(pts.subList(start, i + 1), offsetM)
            result.add((before + uturnArc(pts, i, j, offsetM)).map(::toPos))
            start = j
        }
        result.add(offset(pts.subList(start, pts.size), offsetM).map(::toPos))
        return result
    }

    /** 유턴마다 (들어오는 구간이 끝나는 점 i, 나가는 구간이 시작하는 점 j). 보통 i == j */
    private fun findUturns(p: List<V>): List<Pair<Int, Int>> {
        val turns = ArrayList<Pair<Int, Int>>()
        var i = 1
        while (i <= p.size - 2) {
            val dirIn = p[i] - p[i - 1]
            var span = 0.0
            var found = -1
            var j = i
            while (j <= p.size - 2) {
                if (j > i) span += (p[j] - p[j - 1]).len()
                if (span > UTURN_MAX_SPAN_M) break
                if (angleDeg(dirIn, p[j + 1] - p[j]) >= UTURN_MIN_DEG) {
                    found = j
                    break
                }
                j++
            }
            if (found >= 0) {
                turns.add(i to found)
                i = found + 1
            } else {
                i++
            }
        }
        return turns
    }

    /** 선을 진행 방향 오른쪽으로 d(m)만큼 평행 이동. 꺾인 점은 두 평행선이 만나는 곳으로 옮긴다 */
    private fun offset(line: List<V>, d: Double): List<V> {
        if (line.size < 2) return line
        return line.indices.map { k ->
            val nPrev = if (k > 0) (line[k] - line[k - 1]).right() else null
            val nNext = if (k < line.size - 1) (line[k + 1] - line[k]).right() else null
            val shift = when {
                nPrev == null -> nNext!! * d
                nNext == null -> nPrev * d
                else -> {
                    val m = (nPrev + nNext).unit()
                    // 뾰족하게 꺾인 곳에서 점이 너무 멀리 튀지 않게 최대 2배까지만 늘린다
                    if (m.len() == 0.0) nNext * d else m * (d / max(m.dot(nNext), 0.5))
                }
            }
            line[k] + shift
        }
    }

    /** 유턴 전 선의 끝(오른쪽으로 옮긴 점)에서 유턴 후 선의 시작까지, 진행 방향 앞쪽으로 도는 반원 */
    private fun uturnArc(p: List<V>, i: Int, j: Int, d: Double): List<V> {
        val dirIn = (p[i] - p[i - 1]).unit()
        val dirOut = (p[j + 1] - p[j]).unit()
        val start = p[i] + dirIn.right() * d
        val end = p[j] + dirOut.right() * d
        val center = (start + end) * 0.5
        val radius = (end - start).len() / 2
        if (radius < 0.1) return listOf(end)

        val a0 = atan2(start.y - center.y, start.x - center.x)
        val a1 = atan2(end.y - center.y, end.x - center.x)
        var ccw = a1 - a0
        while (ccw <= 0) ccw += 2 * PI
        while (ccw > 2 * PI) ccw -= 2 * PI
        val cw = ccw - 2 * PI
        val forward = atan2(dirIn.y, dirIn.x)
        val sweep = if (angleGap(a0 + ccw / 2, forward) <= angleGap(a0 + cw / 2, forward)) ccw else cw
        return (1..ARC_STEPS).map { s ->
            val a = a0 + sweep * s / ARC_STEPS
            V(center.x + radius * cos(a), center.y + radius * sin(a))
        }
    }

    private fun angleDeg(a: V, b: V): Double =
        Math.toDegrees(acos(a.unit().dot(b.unit()).coerceIn(-1.0, 1.0)))

    private fun angleGap(a: Double, b: Double): Double {
        var g = (a - b) % (2 * PI)
        if (g < 0) g += 2 * PI
        return min(g, 2 * PI - g)
    }

    private data class V(val x: Double, val y: Double) {
        operator fun plus(o: V) = V(x + o.x, y + o.y)
        operator fun minus(o: V) = V(x - o.x, y - o.y)
        operator fun times(k: Double) = V(x * k, y * k)
        fun dot(o: V) = x * o.x + y * o.y
        fun len() = hypot(x, y)
        fun unit(): V {
            val l = len()
            return if (l == 0.0) V(0.0, 0.0) else V(x / l, y / l)
        }

        /** 진행 방향의 오른쪽 수직 단위벡터 (동쪽으로 가면 남쪽) */
        fun right() = V(y, -x).unit()
    }
}
