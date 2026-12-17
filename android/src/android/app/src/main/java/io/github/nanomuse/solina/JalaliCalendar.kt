package io.github.nanomuse.solina

import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime

/**
 * Jalali (Persian solar) calendar (item 2): conversion both ways, Persian month names,
 * fixed solar holidays of Iran, and parsing Persian date phrases such as
 * "۳۰ آذر" or "فردا ساعت ۷". Lunar holidays move every year and are not guessed here.
 */
object JalaliCalendar {

    data class JalaliDate(val year: Int, val month: Int, val day: Int) {
        override fun toString(): String = "$day ${monthName(month)} $year"
        fun toLocalDate(): LocalDate = jalaliToGregorian(year, month, day)
    }

    val monthNamesFa = listOf(
        "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
        "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
    )

    fun monthName(month: Int): String = monthNamesFa.getOrElse(month - 1) { month.toString() }

    fun today(): JalaliDate = fromGregorian(LocalDate.now())

    fun format(date: LocalDate): String = fromGregorian(date).toString()

    /** Fixed solar holidays of Iran, as (month, day) to Persian name. */
    val fixedHolidays: Map<Pair<Int, Int>, String> = mapOf(
        (1 to 1) to "نوروز",
        (1 to 2) to "نوروز",
        (1 to 3) to "نوروز",
        (1 to 4) to "نوروز",
        (1 to 12) to "روز جمهوری اسلامی",
        (1 to 13) to "روز طبیعت",
        (3 to 14) to "رحلت امام خمینی",
        (3 to 15) to "قیام ۱۵ خرداد",
        (11 to 22) to "پیروزی انقلاب اسلامی",
        (12 to 29) to "ملی شدن صنعت نفت",
    )

    fun holiday(date: JalaliDate): String? = fixedHolidays[date.month to date.day]

    fun isLeapYear(jalaliYear: Int): Boolean = jalCal(jalaliYear).leap == 0

    fun daysInMonth(year: Int, month: Int): Int = when {
        month in 1..6 -> 31
        month in 7..11 -> 30
        month == 12 -> if (isLeapYear(year)) 30 else 29
        else -> 0
    }

    // Conversion arithmetic after the well-known jalaali algorithm (Birashk).
    private val breaks = intArrayOf(
        -61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210,
        1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178,
    )

    private fun div(a: Int, b: Int): Int = a / b
    private fun mod(a: Int, b: Int): Int = a - (a / b) * b

    private data class JalCal(val leap: Int, val gy: Int, val march: Int)

    private fun jalCal(jy: Int): JalCal {
        val bl = breaks.size
        val gy = jy + 621
        var leapJ = -14
        var jp = breaks[0]
        var jump = 0
        for (i in 1 until bl) {
            val jm = breaks[i]
            jump = jm - jp
            if (jy < jm) break
            leapJ += div(jump, 33) * 8 + div(mod(jump, 33), 4)
            jp = jm
        }
        var n = jy - jp
        leapJ += div(n, 33) * 8 + div(mod(n, 33) + 3, 4)
        if (mod(jump, 33) == 4 && jump - n == 4) leapJ += 1
        val leapG = div(gy, 4) - div((div(gy, 100) + 1) * 3, 4) - 150
        val march = 20 + leapJ - leapG
        if (jump - n < 6) n = n - jump + div(jump + 4, 33) * 33
        var leap = mod(mod(n + 1, 33) - 1, 4)
        if (leap == -1) leap = 4
        return JalCal(leap, gy, march)
    }

    private fun g2d(gy: Int, gm: Int, gd: Int): Int {
        var d = div((gy + div(gm - 8, 6) + 100100) * 1461, 4) +
            div(153 * mod(gm + 9, 12) + 2, 5) + gd - 34840408
        d = d - div(div(gy + 100100 + div(gm - 8, 6), 100) * 3, 4) + 752
        return d
    }

    private fun d2g(jdn: Int): LocalDate {
        var j = 4 * jdn + 139361631
        j += div(div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908
        val i = div(mod(j, 1461), 4) * 5 + 308
        val gd = div(mod(i, 153), 5) + 1
        val gm = mod(div(i, 153), 12) + 1
        val gy = div(j, 1461) - 100100 + div(8 - gm, 6)
        return LocalDate.of(gy, gm, gd)
    }

    private fun j2d(jy: Int, jm: Int, jd: Int): Int {
        val r = jalCal(jy)
        return g2d(r.gy, 3, r.march) + (jm - 1) * 31 - div(jm, 7) * (jm - 7) + jd - 1
    }

    private fun d2j(jdn: Int): JalaliDate {
        val gy = d2g(jdn).year
        var jy = gy - 621
        val r = jalCal(jy)
        val jdn1f = g2d(gy, 3, r.march)
        var k = jdn - jdn1f
        if (k >= 0) {
            return if (k <= 185) {
                JalaliDate(jy, 1 + div(k, 31), mod(k, 31) + 1)
            } else {
                k -= 186
                JalaliDate(jy, 7 + div(k, 30), mod(k, 30) + 1)
            }
        }
        jy -= 1
        k += 179
        if (r.leap == 1) k += 1
        return JalaliDate(jy, 7 + div(k, 30), mod(k, 30) + 1)
    }

    fun fromGregorian(date: LocalDate): JalaliDate =
        d2j(g2d(date.year, date.monthValue, date.dayOfMonth))

    fun jalaliToGregorian(year: Int, month: Int, day: Int): LocalDate =
        d2g(j2d(year, month, day))

    /** Persian/Arabic digits to Western digits, for parsing what the user typed. */
    fun normaliseDigits(text: String): String = buildString {
        for (c in text) {
            append(
                when (c) {
                    in '۰'..'۹' -> '0' + (c - '۰')
                    in '٠'..'٩' -> '0' + (c - '٠')
                    else -> c
                },
            )
        }
    }

    /**
     * Parses a Persian date phrase relative to [today]: "فردا ساعت ۷", "پس‌فردا",
     * "امروز", "۳۰ آذر", "30 آذر 1405", "ساعت 19:30". Returns null when nothing matches.
     */
    fun parsePersian(text: String, today: LocalDate = LocalDate.now()): LocalDateTime? {
        val t = normaliseDigits(text).trim()
        if (t.isEmpty()) return null
        var date: LocalDate? = null
        when {
            t.contains("پس‌فردا") || t.contains("پس فردا") -> date = today.plusDays(2)
            t.contains("فردا") -> date = today.plusDays(1)
            t.contains("امروز") -> date = today
            t.contains("دیروز") -> date = today.minusDays(1)
        }
        if (date == null) {
            val monthIndex = monthNamesFa.indexOfFirst { t.contains(it) }
            if (monthIndex >= 0) {
                val numbers = Regex("""\d+""").findAll(t).map { it.value.toInt() }.toList()
                val day = numbers.firstOrNull { it in 1..31 }
                val year = numbers.firstOrNull { it in 1300..1500 }
                    ?: fromGregorian(today).year
                if (day != null) {
                    var candidate = JalaliDate(year, monthIndex + 1, day).toLocalDate()
                    // A bare "30 آذر" that already passed this year means next year.
                    if (numbers.none { it in 1300..1500 } && candidate.isBefore(today)) {
                        candidate = JalaliDate(year + 1, monthIndex + 1, day).toLocalDate()
                    }
                    date = candidate
                }
            }
        }
        val afterSaat = t.substringAfter("ساعت", "")
        val timeMatch = if (afterSaat.isBlank()) null else
            Regex("""(\d{1,2})(?::(\d{2}))?\s*(صبح|ظهر|عصر|شب)?""").find(afterSaat)
        var time = LocalTime.of(9, 0)
        if (timeMatch != null) {
            var hour = timeMatch.groupValues[1].toIntOrNull() ?: 9
            val minute = timeMatch.groupValues[2].toIntOrNull() ?: 0
            when (timeMatch.groupValues[3]) {
                "ظهر", "عصر", "شب" -> if (hour < 12) hour += 12
            }
            if (hour in 0..23 && minute in 0..59) time = LocalTime.of(hour, minute)
        }
        return date?.atTime(time)
    }
}
