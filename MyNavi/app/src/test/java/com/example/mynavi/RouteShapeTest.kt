package com.example.mynavi

import com.example.mynavi.ui.RouteShape
import com.example.mynavi.ui.RouteShape.Pos
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.cos

class RouteShapeTest {

    private val mPerLat = 111_132.0

    // 11/24 유턴 주행에서 서버(카카오)가 준 경로. 유턴 지점 좌표가 두 번 들어 있고, 올 때는 갈 때 좌표를 그대로 되짚는다
    private val uturnPath = listOf(
        Pos(37.347449639401034, 126.6303220146691),
        Pos(37.347433497473574, 126.63594284621463),
        Pos(37.3474304734554, 126.63646206727066),
        Pos(37.34744923454943, 126.63730819510016),
        Pos(37.34744923454943, 126.63730819510016),
        Pos(37.3474304734554, 126.63646206727066),
        Pos(37.347433497473574, 126.63594284621463),
        Pos(37.34744284598409, 126.63285025157536),
    )

    @Test
    fun uturnPathIsSplitAndDrawnOnBothSides() {
        val pieces = RouteShape.pieces(uturnPath, 12.0)
        assertEquals(2, pieces.size)
        val before = pieces[0]
        val after = pieces[1]

        // 갈 때(동쪽)는 오른쪽 = 남쪽으로 12m
        assertEquals(12.0, (uturnPath.first().lat - before.first().lat) * mPerLat, 0.5)
        // 올 때(서쪽)는 오른쪽 = 북쪽으로 12m
        assertEquals(12.0, (after.last().lat - uturnPath.last().lat) * mPerLat, 0.5)

        // 반원은 유턴 지점보다 앞(동쪽)으로 12m 나갔다가 돌아온다
        val mPerLng = 111_320.0 * cos(Math.toRadians(uturnPath[0].lat))
        val apexEast = (before.maxOf { it.lng } - uturnPath[3].lng) * mPerLng
        assertEquals(12.0, apexEast, 0.5)

        // 두 구간은 끊기지 않고 이어진다
        assertEquals(before.last().lat, after.first().lat, 1e-9)
        assertEquals(before.last().lng, after.first().lng, 1e-9)
    }

    @Test
    fun pathWithoutUturnIsUnchanged() {
        val path = listOf(
            Pos(37.4500, 126.6500),
            Pos(37.4500, 126.6550),
            Pos(37.4550, 126.6550),   // 좌회전(90도)은 유턴이 아니다
        )
        val pieces = RouteShape.pieces(path, 12.0)
        assertEquals(1, pieces.size)
        assertSame(path, pieces[0])
    }

    @Test
    fun shortConnectorAtUturnIsTreatedAsOneUturn() {
        // 유턴 지점에 10m짜리 연결 구간(남→북)이 낀 경우
        val dLat = 10.0 / mPerLat
        val path = listOf(
            Pos(37.4500, 126.6500),
            Pos(37.4500, 126.6560),
            Pos(37.4500 + dLat, 126.6560),
            Pos(37.4500 + dLat, 126.6500),
        )
        val pieces = RouteShape.pieces(path, 6.0)
        assertEquals(2, pieces.size)
        assertTrue(pieces[0].first().lat < path[0].lat)    // 갈 때는 남쪽
        assertTrue(pieces[1].last().lat > path[3].lat)     // 올 때는 북쪽
    }
}
