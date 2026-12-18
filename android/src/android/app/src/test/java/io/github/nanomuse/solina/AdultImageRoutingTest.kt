package io.github.nanomuse.solina

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AdultImageRoutingTest {

    private fun allowed(
        provider: String = "",
        model: String = "",
        profile: SolinaProfile = SolinaProfile.PERSONAL,
    ) = SolinaPrefs.Snapshot(
        age18Confirmation = true,
        adultSection = true,
        profile = profile,
        adultImageProviderId = provider,
        adultImageModel = model,
    )

    @Test
    fun configuredProviderIsTheRoute() {
        assertEquals(
            AdultImageRouting.Route.Configured("inst-1", "flux-pro"),
            AdultImageRouting.route(allowed(provider = "inst-1", model = "flux-pro")),
        )
    }

    @Test
    fun noProviderChosenTriesOrdinaryImageModel() {
        assertEquals(
            AdultImageRouting.Route.DefaultImageModel,
            AdultImageRouting.route(allowed()),
        )
    }

    @Test
    fun sectionOffOrUnconfirmedIsNotAllowed() {
        assertEquals(
            AdultImageRouting.Route.NotAllowed,
            AdultImageRouting.route(SolinaPrefs.Snapshot(adultImageProviderId = "inst-1")),
        )
        assertEquals(
            AdultImageRouting.Route.NotAllowed,
            AdultImageRouting.route(
                SolinaPrefs.Snapshot(adultSection = true, adultImageProviderId = "inst-1"),
            ),
        )
    }

    @Test
    fun childAndWorkProfilesKeepAdultOut() {
        assertFalse(allowed(profile = SolinaProfile.CHILD).adultAllowed)
        assertFalse(allowed(profile = SolinaProfile.WORK).adultAllowed)
        assertEquals(
            AdultImageRouting.Route.NotAllowed,
            AdultImageRouting.route(allowed(provider = "inst-1", profile = SolinaProfile.WORK)),
        )
        assertEquals(
            AdultImageRouting.Route.NotAllowed,
            AdultImageRouting.route(allowed(provider = "inst-1", profile = SolinaProfile.CHILD)),
        )
    }

    @Test
    fun providerContentBlocksAreRecognised() {
        assertTrue(AdultImageRouting.looksLikeContentBlock("Blocked by safety filter"))
        assertTrue(AdultImageRouting.looksLikeContentBlock("content_policy_violation"))
        assertTrue(AdultImageRouting.looksLikeContentBlock("Explicit nudity is not allowed"))
        assertFalse(AdultImageRouting.looksLikeContentBlock("Read timed out"))
        assertFalse(AdultImageRouting.looksLikeContentBlock("HTTP 401: invalid api key"))
        assertFalse(AdultImageRouting.looksLikeContentBlock(""))
    }

    @Test
    fun honestFallbackOffersDownload() {
        assertTrue(AdultImageRouting.BLOCKED_FA.contains("دانلود"))
        assertTrue(AdultImageRouting.NO_PROVIDER_FA.contains("دانلود"))
    }
}
