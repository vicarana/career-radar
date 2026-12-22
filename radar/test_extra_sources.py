#!/usr/bin/env python3
"""Offline tests for extra_sources.py: canned JSON, no network.

Run: python3 radar/test_extra_sources.py
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extra_sources  # noqa: E402

SITE = {"tenant": "acme", "wd": "wd5", "site": "Careers", "name": "Acme"}


def wd_page(total, titles):
    return {"total": total, "jobPostings": [
        {"title": t, "externalPath": f"/job/{i}", "locationsText": "Remote, US"}
        for i, t in enumerate(titles)]}


class WorkdayTests(unittest.TestCase):
    def test_pages_until_first_page_total_even_though_later_pages_report_zero(self):
        # Verified live: Workday returns `total` only on page 1, 0 afterwards.
        pages = [wd_page(25, ["a"] * 20), wd_page(0, ["b"] * 5)]
        with mock.patch.object(extra_sources, "_request_json", side_effect=pages) as req:
            rows = list(extra_sources.workday_postings(SITE, "sre"))
        self.assertEqual(len(rows), 25)
        self.assertEqual(req.call_count, 2)

    def test_row_shape_and_url(self):
        with mock.patch.object(extra_sources, "_request_json",
                               return_value=wd_page(1, ["Senior SRE"])):
            row = next(extra_sources.workday_postings(SITE, "sre"))
        self.assertEqual(row["company"], "Acme")
        self.assertEqual(row["url"], "https://acme.wd5.myworkdayjobs.com/Careers/job/0")
        self.assertTrue(row["remote"])

    def test_empty_board_stops_without_looping(self):
        with mock.patch.object(extra_sources, "_request_json",
                               return_value={"total": 0, "jobPostings": []}) as req:
            self.assertEqual(list(extra_sources.workday_postings(SITE, "sre")), [])
        self.assertEqual(req.call_count, 1)

    def test_broad_query_stops_at_page_limit_and_records_it(self):
        # Regression 2026-10-23: unbounded paging of broad queries hung a run.
        extra_sources.TRUNCATED.clear()
        with mock.patch.object(extra_sources, "_request_json",
                               return_value=wd_page(5000, ["a"] * 20)) as req:
            rows = list(extra_sources.workday_postings(SITE, "senior ai lead"))
        self.assertEqual(req.call_count, extra_sources.WORKDAY_MAX_PAGES)
        self.assertEqual(len(rows), 20 * extra_sources.WORKDAY_MAX_PAGES)
        self.assertEqual(extra_sources.TRUNCATED, ["workday:acme:senior ai lead"])


def gob_page(page, pages, n):
    return {"meta": {"page": page, "total_pages": pages}, "data": [{
        "attributes": {"title": f"Senior Cloud Engineer {page}-{i}", "remote": True,
                       "countries": ["Chile", "Remote"], "min_salary": 3400, "max_salary": 4400,
                       "description": "<p>Run <b>kubernetes</b></p>",
                       "company": {"data": {"attributes": {"name": "Acme SpA"}}}},
        "links": {"public_url": f"https://www.getonbrd.com/jobs/{page}-{i}"}}
        for i in range(n)]}


class GetOnBoardTests(unittest.TestCase):
    def test_walks_every_page(self):
        pages = [gob_page(1, 2, 3), gob_page(2, 2, 2)]
        with mock.patch.object(extra_sources, "_request_json", side_effect=pages):
            rows = list(extra_sources.getonboard_postings("devops"))
        self.assertEqual(len(rows), 5)

    def test_normalizes_fields_salary_annualized_and_html_stripped(self):
        with mock.patch.object(extra_sources, "_request_json", return_value=gob_page(1, 1, 1)):
            row = next(extra_sources.getonboard_postings("devops"))
        self.assertEqual(row["company"], "Acme SpA")
        self.assertEqual(row["location"], "Chile, Remote")
        self.assertEqual((row["salary_min"], row["salary_max"]), (3400 * 12, 4400 * 12))
        self.assertNotIn("<", row["desc"])
        self.assertIn("kubernetes", row["desc"])

    def test_stops_at_page_limit_and_records_it(self):
        extra_sources.TRUNCATED.clear()
        with mock.patch.object(extra_sources, "_request_json",
                               return_value=gob_page(1, 99, 1)) as req:
            list(extra_sources.getonboard_postings("devops"))
        self.assertEqual(req.call_count, extra_sources.GETONBOARD_MAX_PAGES)
        self.assertEqual(extra_sources.TRUNCATED, ["getonboard:devops"])

    def test_missing_salary_stays_none_not_zero(self):
        page = gob_page(1, 1, 1)
        page["data"][0]["attributes"].update(min_salary=None, max_salary=None)
        with mock.patch.object(extra_sources, "_request_json", return_value=page):
            row = next(extra_sources.getonboard_postings("devops"))
        self.assertIsNone(row["salary_min"])


def amz_page(hits, n, intern_at=None):
    return {"hits": hits, "jobs": [
        {"title": f"DevOps Engineer {i}", "location": "US, WA, Seattle",
         "normalized_location": "Seattle, Washington, USA", "job_path": f"/en/jobs/{i}/x",
         "description_short": "Run <b>aws</b>", "basic_qualifications": "python", "is_intern": i == intern_at}
        for i in range(n)]}


class AmazonTests(unittest.TestCase):
    def test_pages_by_offset_and_skips_interns(self):
        pages = [amz_page(150, 100, intern_at=0), amz_page(150, 50)]
        with mock.patch.object(extra_sources, "_request_json", side_effect=pages) as req:
            rows = list(extra_sources.amazon_postings("devops"))
        self.assertEqual(len(rows), 149)  # 150 minus the one intern
        self.assertIn("offset=100", req.call_args_list[1][0][0])

    def test_row_shape(self):
        with mock.patch.object(extra_sources, "_request_json", return_value=amz_page(1, 1)):
            row = next(extra_sources.amazon_postings("devops"))
        self.assertEqual(row["company"], "Amazon")
        self.assertEqual(row["url"], "https://www.amazon.jobs/en/jobs/0/x")
        self.assertEqual(row["location"], "Seattle, Washington, USA")
        self.assertIn("aws", row["desc"])
        self.assertNotIn("<", row["desc"])

    def test_page_limit_is_recorded(self):
        extra_sources.TRUNCATED.clear()
        with mock.patch.object(extra_sources, "_request_json", return_value=amz_page(9999, 100)) as req:
            list(extra_sources.amazon_postings("devops"))
        self.assertEqual(req.call_count, extra_sources.AMAZON_MAX_PAGES)
        self.assertEqual(extra_sources.TRUNCATED, ["amazon:devops"])


def ms_page(count, n):
    return {"data": {"count": count, "positions": [
        {"name": f"Senior SRE {i}", "locations": ["India, Hyderabad", "US, Redmond"],
         "positionUrl": f"/careers/job/{i}", "workLocationOption": "remote",
         "department": "Site Reliability Engineering"} for i in range(n)]}}


class MicrosoftTests(unittest.TestCase):
    def test_pages_by_start_until_count(self):
        pages = [ms_page(15, 10), ms_page(15, 5)]
        with mock.patch.object(extra_sources, "_request_json", side_effect=pages) as req:
            rows = list(extra_sources.microsoft_postings("sre"))
        self.assertEqual(len(rows), 15)
        self.assertIn("start=10", req.call_args_list[1][0][0])

    def test_row_shape(self):
        with mock.patch.object(extra_sources, "_request_json", return_value=ms_page(1, 1)):
            row = next(extra_sources.microsoft_postings("sre"))
        self.assertEqual(row["company"], "Microsoft")
        self.assertEqual(row["url"], "https://apply.careers.microsoft.com/careers/job/0")
        self.assertEqual(row["location"], "India, Hyderabad; US, Redmond")
        self.assertTrue(row["remote"])

    def test_page_limit_is_recorded(self):
        extra_sources.TRUNCATED.clear()
        with mock.patch.object(extra_sources, "_request_json", return_value=ms_page(9999, 10)) as req:
            list(extra_sources.microsoft_postings("sre"))
        self.assertEqual(req.call_count, extra_sources.MICROSOFT_MAX_PAGES)
        self.assertEqual(extra_sources.TRUNCATED, ["microsoft:sre"])


def him_job(title="Senior DevOps Engineer", company="Acme Remote", restrictions=(),
            min_salary=90000, max_salary=120000, period="annual", currency="USD",
            expiry=None, desc="<p>Run <b>kubernetes</b></p>"):
    return {"title": title, "companyName": company, "excerpt": "short",
            "locationRestrictions": list(restrictions), "minSalary": min_salary,
            "maxSalary": max_salary, "salaryPeriod": period, "currency": currency,
            "description": desc,
            "applicationLink": "https://himalayas.app/companies/acme/jobs/1?utm_source=api",
            "guid": "https://himalayas.app/companies/acme/jobs/1",
            "expiryDate": expiry, "pubDate": 1}


def him_page(jobs):
    return {"comments": "...", "updatedAt": 1, "offset": 0, "limit": 20,
            "totalCount": len(jobs), "jobs": jobs}


class HimalayasTests(unittest.TestCase):
    def test_walks_every_page_until_empty(self):
        pages = [him_page([him_job(), him_job()]), him_page([him_job()]), him_page([])]
        with mock.patch.object(extra_sources, "_request_json", side_effect=pages):
            rows = list(extra_sources.himalayas_postings("devops"))
        self.assertEqual(len(rows), 3)

    def test_row_shape_remote_true_and_html_stripped(self):
        with mock.patch.object(extra_sources, "_request_json",
                               return_value=him_page([him_job()])):
            row = next(extra_sources.himalayas_postings("devops"))
        self.assertEqual(row["company"], "Acme Remote")
        self.assertEqual(row["url"], "https://himalayas.app/companies/acme/jobs/1?utm_source=api")
        self.assertTrue(row["remote"])
        self.assertNotIn("<", row["desc"])
        self.assertIn("kubernetes", row["desc"])

    def test_salary_annualized_from_monthly_usd(self):
        with mock.patch.object(extra_sources, "_request_json", return_value=him_page(
                [him_job(min_salary=5000, max_salary=7000, period="monthly")])):
            row = next(extra_sources.himalayas_postings("devops"))
        self.assertEqual((row["salary_min"], row["salary_max"]), (60000, 84000))

    def test_non_usd_salary_left_unconverted_as_none(self):
        # No live FX feed in this stdlib-only module: converting EUR/MXN/etc.
        # to USD would mean guessing a rate, so it's left None instead (see
        # extra_sources.himalayas_postings docstring).
        with mock.patch.object(extra_sources, "_request_json",
                               return_value=him_page([him_job(currency="EUR")])):
            row = next(extra_sources.himalayas_postings("devops"))
        self.assertIsNone(row["salary_min"])
        self.assertIsNone(row["salary_max"])

    def test_keeps_worldwide_and_latam_skips_everything_else(self):
        jobs = [him_job(title="Worldwide role", restrictions=[]),
                him_job(title="Chile role", restrictions=["Chile"]),
                him_job(title="Philippines role", restrictions=["Philippines"])]
        with mock.patch.object(extra_sources, "_request_json",
                               side_effect=[him_page(jobs), him_page([])]):
            rows = list(extra_sources.himalayas_postings("devops"))
        self.assertEqual({r["title"] for r in rows}, {"Worldwide role", "Chile role"})

    def test_expired_job_is_dropped(self):
        import time
        jobs = [him_job(title="Expired", expiry=time.time() - 3600),
                him_job(title="Live", expiry=time.time() + 3600)]
        with mock.patch.object(extra_sources, "_request_json",
                               side_effect=[him_page(jobs), him_page([])]):
            rows = list(extra_sources.himalayas_postings("devops"))
        self.assertEqual([r["title"] for r in rows], ["Live"])

    def test_stops_at_page_limit_and_records_it(self):
        extra_sources.TRUNCATED.clear()
        with mock.patch.object(extra_sources, "_request_json",
                               return_value=him_page([him_job()])) as req:
            list(extra_sources.himalayas_postings("devops"))
        self.assertEqual(req.call_count, extra_sources.HIMALAYAS_MAX_PAGES)
        self.assertEqual(extra_sources.TRUNCATED, ["himalayas:devops"])


class RetryTests(unittest.TestCase):
    class _Resp:
        def __init__(self, body):
            self._b = body

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    @staticmethod
    def _err(code, retry_after=None):
        import urllib.error
        hdrs = {"Retry-After": retry_after} if retry_after else {}
        return urllib.error.HTTPError("u", code, "x", hdrs, None)

    def test_retries_429_then_succeeds_honoring_retry_after(self):
        ok = self._Resp(b'{"a": 1}')
        with mock.patch("urllib.request.urlopen", side_effect=[self._err(429, "7"), self._err(429), ok]), \
                mock.patch.object(extra_sources.time, "sleep") as sleep:
            self.assertEqual(extra_sources._request_json("http://x"), {"a": 1})
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [7.0, 4])

    def test_gives_up_after_max_retries_and_raises(self):
        import urllib.error
        errs = [self._err(429) for _ in range(extra_sources.RETRY_MAX + 1)]
        with mock.patch("urllib.request.urlopen", side_effect=errs) as op, \
                mock.patch.object(extra_sources.time, "sleep"):
            with self.assertRaises(urllib.error.HTTPError):
                extra_sources._request_json("http://x")
        self.assertEqual(op.call_count, extra_sources.RETRY_MAX + 1)

    def test_non_retryable_error_raises_immediately(self):
        import urllib.error
        with mock.patch("urllib.request.urlopen", side_effect=[self._err(404)]) as op, \
                mock.patch.object(extra_sources.time, "sleep") as sleep:
            with self.assertRaises(urllib.error.HTTPError):
                extra_sources._request_json("http://x")
        self.assertEqual(op.call_count, 1)
        sleep.assert_not_called()

    def test_retry_wait_is_capped(self):
        self.assertEqual(extra_sources._retry_wait(self._err(429, "999"), 0), 30.0)

    def test_pause_applies_after_success(self):
        with mock.patch("urllib.request.urlopen", return_value=self._Resp(b"{}")), \
                mock.patch.object(extra_sources.time, "sleep") as sleep:
            extra_sources._request_json("http://x", pause=0.5)
        sleep.assert_called_once_with(0.5)


if __name__ == "__main__":
    unittest.main()
