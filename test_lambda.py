# Copyright (C) 2024 Kevin Ewoldt
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace
from datetime import datetime, timedelta
import json
from bs4 import BeautifulSoup

# Import functions from lambda_function
from lambda_function import (
    get_first_monday_of_month,
    is_federal_holiday,
    get_next_business_day,
    get_auction_date,
    fetch_and_parse_webpage,
    strip_json_fence,
    process_pdf_with_bedrock,
)


class TestDateMethods(unittest.TestCase):
    """Test cases for date calculation methods"""
    
    def test_get_first_monday_of_month(self):
        """Test getting first Monday of various months"""
        # January 2025 - first day is Wednesday, so first Monday is Jan 6
        result = get_first_monday_of_month(2025, 1)
        self.assertEqual(result.date(), datetime(2025, 1, 6).date())
        
        # September 2025 - the 1st is itself a Monday
        result = get_first_monday_of_month(2025, 9)
        self.assertEqual(result.date(), datetime(2025, 9, 1).date())

        # December 2025 and June 2026 also start on a Monday
        self.assertEqual(get_first_monday_of_month(2025, 12).date(), datetime(2025, 12, 1).date())
        self.assertEqual(get_first_monday_of_month(2026, 6).date(), datetime(2026, 6, 1).date())
        
        # February 2025 - first day is Saturday, so first Monday is Feb 3
        result = get_first_monday_of_month(2025, 2)
        self.assertEqual(result.date(), datetime(2025, 2, 3).date())
    
    def test_is_federal_holiday(self):
        """Test federal holiday detection"""
        # New Year's Day
        new_years = datetime(2025, 1, 1)
        self.assertTrue(is_federal_holiday(new_years))
        
        # July 4th
        july_4th = datetime(2025, 7, 4)
        self.assertTrue(is_federal_holiday(july_4th))
        
        # Labor Day 2025 (first Monday in September = Sept 1)
        labor_day = datetime(2025, 9, 1)
        self.assertTrue(is_federal_holiday(labor_day))
        
        # Regular day
        regular_day = datetime(2025, 3, 15)
        self.assertFalse(is_federal_holiday(regular_day))
        
        # Not Labor Day (second Monday in September)
        not_labor_day = datetime(2025, 9, 8)
        self.assertFalse(is_federal_holiday(not_labor_day))
    
    def test_get_next_business_day(self):
        """Test getting next business day"""
        # Friday -> Monday
        friday = datetime(2025, 1, 3)  # Jan 3, 2025 is Friday
        result = get_next_business_day(friday)
        self.assertEqual(result.date(), datetime(2025, 1, 6).date())  # Monday
        
        # Saturday -> Monday
        saturday = datetime(2025, 1, 4)  # Jan 4, 2025 is Saturday
        result = get_next_business_day(saturday)
        self.assertEqual(result.date(), datetime(2025, 1, 6).date())  # Monday
        
        # Sunday -> Monday
        sunday = datetime(2025, 1, 5)  # Jan 5, 2025 is Sunday
        result = get_next_business_day(sunday)
        self.assertEqual(result.date(), datetime(2025, 1, 6).date())  # Monday
        
        # Monday -> Tuesday
        monday = datetime(2025, 1, 6)  # Jan 6, 2025 is Monday
        result = get_next_business_day(monday)
        self.assertEqual(result.date(), datetime(2025, 1, 7).date())  # Tuesday
    
    @patch('lambda_function.logger')
    def test_get_auction_date_regular_month(self, mock_logger):
        """Test auction date calculation for regular month"""
        # March 2025 - first Monday is March 3, not a holiday
        result = get_auction_date(2025, 3)
        self.assertEqual(result.date(), datetime(2025, 3, 3).date())
        
        # Verify logging
        mock_logger.info.assert_called_with("Auction date set to first Monday: 2025-03-03")
    
    @patch('lambda_function.logger')
    def test_get_auction_date_with_holiday(self, mock_logger):
        """Test auction date calculation when first Monday is a holiday"""
        # September 2025 - first Monday is Sept 1 (Labor Day); the county held
        # the sale on the following Monday, Sept 8
        result = get_auction_date(2025, 9)
        self.assertEqual(result.date(), datetime(2025, 9, 8).date())

        # The holiday move is an assumption, so it is logged as a warning
        self.assertIn("2025-09-01 is a federal holiday", mock_logger.warning.call_args[0][0])

    @patch('lambda_function.logger')
    def test_get_auction_date_edge_months(self, mock_logger):
        """Months that start on a Monday, and every holiday that can fall on a first Monday"""
        cases = {
            (2025, 12): datetime(2025, 12, 1),  # 1st is a Monday, not a holiday
            (2026, 6): datetime(2026, 6, 1),    # 1st is a Monday, not a holiday
            (2026, 9): datetime(2026, 9, 14),   # Labor Day Sept 7 -> following Monday
            (2029, 1): datetime(2029, 1, 8),    # New Year's Day on a Monday
            (2022, 7): datetime(2022, 7, 11),   # July 4th is the first Monday
            (2027, 1): datetime(2027, 1, 4),    # Jan 1 is a Friday, no holiday move
        }
        for (year, month), expected in cases.items():
            with self.subTest(year=year, month=month):
                self.assertEqual(get_auction_date(year, month).date(), expected.date())


class TestFileTypeValidation(unittest.TestCase):
    """Test cases for file type validation"""
    
    def test_pdf_content_type_validation(self):
        """Test PDF validation by content-type header"""
        # Mock response with PDF content-type
        mock_response = MagicMock()
        mock_response.headers = {'content-type': 'application/pdf'}
        mock_response.content = b'%PDF-1.4 fake pdf content'
        
        content_type = mock_response.headers.get('content-type', '').lower()
        file_extension = 'pdf'
        
        is_pdf = (
            'application/pdf' in content_type or 
            file_extension == 'pdf' or
            mock_response.content.startswith(b'%PDF')
        )
        
        self.assertTrue(is_pdf)
    
    def test_xls_content_type_rejection(self):
        """Test XLS file rejection"""
        # Mock response with Excel content-type
        mock_response = MagicMock()
        mock_response.headers = {'content-type': 'application/vnd.ms-excel'}
        mock_response.content = b'Excel file content'
        
        content_type = mock_response.headers.get('content-type', '').lower()
        file_extension = 'xls'
        
        is_pdf = (
            'application/pdf' in content_type or 
            file_extension == 'pdf' or
            mock_response.content.startswith(b'%PDF')
        )
        
        self.assertFalse(is_pdf)
    
    def test_pdf_magic_number_validation(self):
        """Test PDF validation by magic number"""
        # Mock response with PDF magic number but wrong content-type
        mock_response = MagicMock()
        mock_response.headers = {'content-type': 'application/octet-stream'}
        mock_response.content = b'%PDF-1.7 actual pdf content'
        
        content_type = mock_response.headers.get('content-type', '').lower()
        file_extension = 'unknown'
        
        is_pdf = (
            'application/pdf' in content_type or 
            file_extension == 'pdf' or
            mock_response.content.startswith(b'%PDF')
        )
        
        self.assertTrue(is_pdf)
    
    def test_file_extension_validation(self):
        """Test PDF validation by file extension"""
        # Mock response with PDF extension but missing content-type
        mock_response = MagicMock()
        mock_response.headers = {}
        mock_response.content = b'some content without PDF header'
        
        content_type = mock_response.headers.get('content-type', '').lower()
        file_extension = 'pdf'
        
        is_pdf = (
            'application/pdf' in content_type or 
            file_extension == 'pdf' or
            mock_response.content.startswith(b'%PDF')
        )
        
        self.assertTrue(is_pdf)


class TestHTMLParsing(unittest.TestCase):
    """Test cases for HTML parsing functionality"""
    
    def setUp(self):
        """Set up test HTML samples"""
        self.valid_html = """
        <html>
            <body>
                <div class="fr-view">
                    <ul>
                        <li><a href="/documents/foreclosure-jan-2025.pdf">January 2025</a></li>
                        <li><a href="/documents/foreclosure-feb-2025.pdf">February 2025</a></li>
                    </ul>
                </div>
            </body>
        </html>
        """
        
        self.missing_fr_view_html = """
        <html>
            <body>
                <div class="other-class">
                    <ul>
                        <li><a href="/documents/foreclosure-jan-2025.pdf">January 2025</a></li>
                    </ul>
                </div>
            </body>
        </html>
        """
        
        self.missing_li_html = """
        <html>
            <body>
                <div class="fr-view">
                    <p>No list items here</p>
                </div>
            </body>
        </html>
        """
        
        self.missing_link_html = """
        <html>
            <body>
                <div class="fr-view">
                    <ul>
                        <li>January 2025 (no link)</li>
                    </ul>
                </div>
            </body>
        </html>
        """
    
    def test_parse_valid_html(self):
        """Test parsing valid HTML structure"""
        soup = BeautifulSoup(self.valid_html, 'html.parser')
        
        # Find .fr-view element
        fr_view = soup.find(class_='fr-view')
        self.assertIsNotNone(fr_view)
        
        # Find li element
        li_element = fr_view.find('li')
        self.assertIsNotNone(li_element)
        
        # Find first link
        first_link = li_element.find('a')
        self.assertIsNotNone(first_link)
        self.assertEqual(first_link['href'], '/documents/foreclosure-jan-2025.pdf')
        self.assertEqual(first_link.get_text(strip=True), 'January 2025')
    
    def test_parse_missing_fr_view(self):
        """Test parsing HTML missing .fr-view element"""
        soup = BeautifulSoup(self.missing_fr_view_html, 'html.parser')
        
        fr_view = soup.find(class_='fr-view')
        self.assertIsNone(fr_view)
    
    def test_parse_missing_li(self):
        """Test parsing HTML missing li element"""
        soup = BeautifulSoup(self.missing_li_html, 'html.parser')
        
        fr_view = soup.find(class_='fr-view')
        self.assertIsNotNone(fr_view)
        
        li_element = fr_view.find('li')
        self.assertIsNone(li_element)
    
    def test_parse_missing_link(self):
        """Test parsing HTML missing link in li element"""
        soup = BeautifulSoup(self.missing_link_html, 'html.parser')
        
        fr_view = soup.find(class_='fr-view')
        self.assertIsNotNone(fr_view)
        
        li_element = fr_view.find('li')
        self.assertIsNotNone(li_element)
        
        first_link = li_element.find('a')
        self.assertIsNone(first_link)
    
    def test_construct_pdf_url(self):
        """Test PDF URL construction"""
        base_url = 'https://www.gtcounty.org'
        
        # Relative URL
        relative_href = '/documents/foreclosure-jan-2025.pdf'
        if relative_href.startswith('/'):
            pdf_url = base_url + relative_href
        else:
            pdf_url = relative_href
        self.assertEqual(pdf_url, 'https://www.gtcounty.org/documents/foreclosure-jan-2025.pdf')
        
        # Absolute URL
        absolute_href = 'https://www.gtcounty.org/documents/foreclosure-jan-2025.pdf'
        if absolute_href.startswith('/'):
            pdf_url = base_url + absolute_href
        else:
            pdf_url = absolute_href
        self.assertEqual(pdf_url, 'https://www.gtcounty.org/documents/foreclosure-jan-2025.pdf')


class TestMonthFiltering(unittest.TestCase):
    """Test cases for month filtering logic"""
    
    def test_parse_month_from_link_text(self):
        """Test parsing month/year from link text"""
        # Valid month formats
        test_cases = [
            ("January 2025", datetime(2025, 1, 1)),
            ("February 2025", datetime(2025, 2, 1)),
            ("December 2024", datetime(2024, 12, 1)),
            ("September 2025", datetime(2025, 9, 1))
        ]
        
        for link_text, expected_date in test_cases:
            try:
                auction_month_date = datetime.strptime(link_text, '%B %Y')
                self.assertEqual(auction_month_date.year, expected_date.year)
                self.assertEqual(auction_month_date.month, expected_date.month)
            except ValueError:
                self.fail(f"Failed to parse valid date: {link_text}")
    
    def test_invalid_month_format(self):
        """Test handling invalid month format"""
        invalid_formats = [
            "Jan 2025",
            "January",
            "2025",
            "Invalid Text",
            "13th Month 2025"
        ]
        
        for link_text in invalid_formats:
            with self.assertRaises(ValueError):
                datetime.strptime(link_text, '%B %Y')
    
    def test_future_month_filtering(self):
        """Test future month filtering logic"""
        # Mock current date as January 15, 2025
        with patch('lambda_function.datetime') as mock_datetime:
            mock_datetime.now.return_value = datetime(2025, 1, 15)
            mock_datetime.strptime = datetime.strptime
            mock_datetime.side_effect = lambda *args, **kwargs: datetime(*args, **kwargs)
            
            current_date = mock_datetime.now()
            current_month_start = datetime(current_date.year, current_date.month, 1)
            
            # Test cases: (link_text, should_process). The current month is
            # treated as upcoming — only strictly-past months are skipped.
            test_cases = [
                ("December 2024", False),  # Past month
                ("January 2025", True),    # Current month — processed
                ("February 2025", True),   # Future month
                ("March 2025", True),      # Future month
            ]

            for link_text, should_process in test_cases:
                auction_month_date = datetime.strptime(link_text, '%B %Y')
                is_upcoming = auction_month_date >= current_month_start
                self.assertEqual(is_upcoming, should_process,
                               f"Month filtering failed for {link_text}")


def _make_response(html, final_url):
    """Build a fake requests.Response-like object for a fetched page."""
    response = MagicMock()
    response.content = html.encode('utf-8')
    response.url = final_url            # final URL after any redirects
    response.status_code = 200
    response.raise_for_status.return_value = None
    return response


def _page_html(items):
    """
    Build HTML matching the live Georgetown County page structure:
    an <h2>Upcoming Foreclosure Sales</h2> followed by a sibling <ul> of
    <li><a href=...>Month Year</a></li> entries (newest first).

    `items` is a list of (link_text, href) tuples.
    """
    lis = "\n".join(
        f'<li><a href="{href}">{text}</a></li>' for text, href in items
    )
    return f"""
    <html><body>
      <div class="widget">
        <h2>Bidding on Foreclosures</h2>
        <p>Some intro text.</p>
        <h2>Upcoming Foreclosure Sales</h2>
        <ul>
          {lis}
        </ul>
      </div>
    </body></html>
    """


class TestFetchAndParseWebpage(unittest.TestCase):
    """
    End-to-end tests for fetch_and_parse_webpage — the function that actually
    scrapes the page and builds the PDF URL. These mirror the live page markup
    (relative /DocumentCenter/View/<id> links under the "Upcoming Foreclosure
    Sales" h2) rather than the hypothetical .fr-view markup in TestHTMLParsing.
    """

    def _run(self, html, final_url, now):
        """Invoke fetch_and_parse_webpage with a mocked session and clock."""
        session = MagicMock()
        session.get.return_value = _make_response(html, final_url)

        with patch('lambda_function.datetime') as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.strptime = datetime.strptime
            # Allow real datetime(...) construction used by the date helpers.
            mock_dt.side_effect = lambda *a, **k: datetime(*a, **k)
            return fetch_and_parse_webpage(session, 'https://example.test/page')

    def test_future_month_builds_pdf_url_on_redirected_domain(self):
        """A future month yields a PDF URL resolved against the final page URL."""
        html = _page_html([
            ("October 2026", "/DocumentCenter/View/4200"),
            ("August 2026", "/DocumentCenter/View/4145"),
        ])
        # COUNTY_URL pointed at the old domain but redirected to the new one;
        # response.url reflects the new domain, so the PDF link must too.
        pdf_url, month_date, auction_date = self._run(
            html,
            final_url='https://www.gtcountysc.gov/223/Foreclosure-Sales',
            now=datetime(2026, 8, 2),
        )
        self.assertEqual(
            pdf_url, 'https://www.gtcountysc.gov/DocumentCenter/View/4200'
        )
        # 2nd element is the month label string, consistent with the skip path.
        self.assertEqual(month_date, 'October 2026')
        # First Monday of October 2026 is the 5th; not one of the 3 holidays.
        self.assertEqual(auction_date.date(), datetime(2026, 10, 5).date())

    def test_absolute_href_is_preserved(self):
        """An already-absolute href is returned unchanged."""
        html = _page_html([
            ("September 2026",
             "https://cdn.example.gov/DocumentCenter/View/4200"),
        ])
        pdf_url, _, _ = self._run(
            html,
            final_url='https://www.gtcountysc.gov/223/Foreclosure-Sales',
            now=datetime(2026, 8, 2),
        )
        self.assertEqual(
            pdf_url, 'https://cdn.example.gov/DocumentCenter/View/4200'
        )

    def test_current_month_is_processed(self):
        """The current month is processed — its sale (first Monday) may still be ahead."""
        html = _page_html([("August 2026", "/DocumentCenter/View/4145")])
        pdf_url, month_date, auction_date = self._run(
            html,
            final_url='https://www.gtcountysc.gov/223/Foreclosure-Sales',
            now=datetime(2026, 8, 2),
        )
        self.assertEqual(
            pdf_url, 'https://www.gtcountysc.gov/DocumentCenter/View/4145'
        )
        # 2nd element is the month label string, consistent with the skip path.
        self.assertEqual(month_date, 'August 2026')
        # First Monday of August 2026 is the 3rd; not a holiday.
        self.assertEqual(auction_date.date(), datetime(2026, 8, 3).date())

    def test_past_month_is_skipped(self):
        """A past month is skipped."""
        html = _page_html([("July 2026", "/DocumentCenter/View/4110")])
        pdf_url, _, auction_date = self._run(
            html,
            final_url='https://www.gtcountysc.gov/223/Foreclosure-Sales',
            now=datetime(2026, 8, 2),
        )
        self.assertIsNone(pdf_url)
        self.assertIsNone(auction_date)

    def test_holiday_month_bumps_auction_date(self):
        """September's first Monday is Labor Day; verify the bump.

        For 2027, the first Monday of September falls on the 6th (Labor Day),
        so the sale moves to the following Monday, the 13th.
        """
        html = _page_html([("September 2027", "/DocumentCenter/View/9999")])
        _, _, auction_date = self._run(
            html,
            final_url='https://www.gtcountysc.gov/223/Foreclosure-Sales',
            now=datetime(2026, 8, 2),
        )
        self.assertEqual(auction_date.date(), datetime(2027, 9, 13).date())

    def test_missing_h2_raises(self):
        html = "<html><body><ul><li><a href='/x'>August 2026</a></li></ul></body></html>"
        session = MagicMock()
        session.get.return_value = _make_response(
            html, 'https://www.gtcountysc.gov/223/Foreclosure-Sales'
        )
        with self.assertRaises(Exception) as ctx:
            fetch_and_parse_webpage(session, 'https://example.test/page')
        self.assertIn('Upcoming Foreclosure Sales', str(ctx.exception))

    def test_missing_link_raises(self):
        html = """
        <html><body>
          <h2>Upcoming Foreclosure Sales</h2>
          <ul><li>September 2026 (no link)</li></ul>
        </body></html>
        """
        session = MagicMock()
        session.get.return_value = _make_response(
            html, 'https://www.gtcountysc.gov/223/Foreclosure-Sales'
        )
        with self.assertRaises(Exception) as ctx:
            fetch_and_parse_webpage(session, 'https://example.test/page')
        self.assertIn('link', str(ctx.exception).lower())

    def test_unparseable_month_falls_back_to_current_month(self):
        """Non-'Month Year' link text falls back to current-month auction date."""
        html = _page_html([("Latest Sales", "/DocumentCenter/View/4145")])
        pdf_url, month_date, auction_date = self._run(
            html,
            final_url='https://www.gtcountysc.gov/223/Foreclosure-Sales',
            now=datetime(2026, 8, 2),
        )
        # Fallback still produces a PDF URL (does not skip).
        self.assertEqual(
            pdf_url, 'https://www.gtcountysc.gov/DocumentCenter/View/4145'
        )
        # First Monday of the current month (Aug 2026) is the 3rd.
        self.assertEqual(auction_date.date(), datetime(2026, 8, 3).date())


class TestStripJsonFence(unittest.TestCase):
    """Tests for stripping markdown code fences from Bedrock JSON output."""

    def test_fenced_json_array(self):
        raw = '```json\n[\n  {"caseNumber": "2026-166"}\n]\n```'
        self.assertEqual(
            json.loads(strip_json_fence(raw)),
            [{"caseNumber": "2026-166"}],
        )

    def test_bare_json_array(self):
        raw = '[{"caseNumber": "2026-139"}]'
        self.assertEqual(
            json.loads(strip_json_fence(raw)),
            [{"caseNumber": "2026-139"}],
        )

    def test_fence_without_language_tag(self):
        raw = '```\n[{"a": 1}]\n```'
        self.assertEqual(json.loads(strip_json_fence(raw)), [{"a": 1}])

    def test_prose_around_json(self):
        raw = 'Here are the records:\n[{"a": 1}]\nThanks!'
        self.assertEqual(json.loads(strip_json_fence(raw)), [{"a": 1}])


@patch.dict('os.environ', {'MODEL_ID': 'us.anthropic.claude-sonnet-5-5'})
@patch('lambda_function.AnthropicBedrock')
class TestProcessPdfWithBedrock(unittest.TestCase):
    """Tests for the Bedrock request and response handling, with the SDK client mocked."""

    RECORDS = [{"caseNumber": "2026-166", "address": "1 Front St", "city": "Georgetown"}]

    def _mock_response(self, mock_bedrock_cls, content, stop_reason="end_turn", stop_details=None):
        response = SimpleNamespace(content=content, stop_reason=stop_reason, stop_details=stop_details)
        create = mock_bedrock_cls.return_value.messages.create
        create.return_value = response
        return create

    def _text_block(self, text):
        return SimpleNamespace(type="text", text=text)

    def test_request_has_no_assistant_prefill(self, mock_bedrock_cls):
        create = self._mock_response(mock_bedrock_cls, [self._text_block(json.dumps(self.RECORDS))])

        process_pdf_with_bedrock(b'%PDF-1.4 test', '2026-11-02')

        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs['model'], 'us.anthropic.claude-sonnet-5-5')
        self.assertEqual([m['role'] for m in kwargs['messages']], ['user'])

    def test_thinking_block_then_fenced_json(self, mock_bedrock_cls):
        fenced = '```json\n' + json.dumps(self.RECORDS) + '\n```'
        self._mock_response(mock_bedrock_cls, [
            SimpleNamespace(type="thinking", thinking="Reading the table..."),
            self._text_block(fenced),
        ])

        result = process_pdf_with_bedrock(b'%PDF-1.4 test', '2026-11-02')

        self.assertEqual(result, self.RECORDS)

    def test_refusal_raises(self, mock_bedrock_cls):
        self._mock_response(mock_bedrock_cls, [], stop_reason="refusal", stop_details={"type": "refusal"})

        with self.assertRaises(Exception) as ctx:
            process_pdf_with_bedrock(b'%PDF-1.4 test', '2026-11-02')
        self.assertIn('declined', str(ctx.exception))

    def test_max_tokens_with_complete_json_warns_and_returns(self, mock_bedrock_cls):
        self._mock_response(mock_bedrock_cls, [self._text_block(json.dumps(self.RECORDS))], stop_reason="max_tokens")

        with self.assertLogs(level='WARNING') as logs:
            result = process_pdf_with_bedrock(b'%PDF-1.4 test', '2026-11-02')

        self.assertEqual(result, self.RECORDS)
        self.assertTrue(any('max_tokens' in line for line in logs.output))

    def test_max_tokens_with_truncated_json_raises(self, mock_bedrock_cls):
        self._mock_response(mock_bedrock_cls, [self._text_block('[{"caseNumber": "2026-166", "addr')], stop_reason="max_tokens")

        with self.assertRaises(Exception) as ctx:
            process_pdf_with_bedrock(b'%PDF-1.4 test', '2026-11-02')
        self.assertIn('Failed to parse', str(ctx.exception))

    def test_missing_model_id_raises(self, mock_bedrock_cls):
        with patch.dict('os.environ', {'MODEL_ID': ''}):
            with self.assertRaises(ValueError):
                process_pdf_with_bedrock(b'%PDF-1.4 test', '2026-11-02')


if __name__ == '__main__':
    # Run specific test suites
    unittest.main(verbosity=2)