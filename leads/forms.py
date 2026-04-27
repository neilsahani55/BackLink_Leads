"""Forms for keyword-based scan creation. No limits on keywords or leads."""
from django import forms


class NewScanForm(forms.Form):
    keywords = forms.CharField(
        label="Search Keywords",
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 6,
            "placeholder": "voip software\nbusiness phone system\ncall center\ncloud telephony\nunified communications",
        }),
        help_text="One keyword or phrase per line. Unlimited keywords allowed — more keywords = more leads.",
    )
    max_leads = forms.IntegerField(
        initial=300,
        min_value=10,
        label="Max leads to find",
        widget=forms.NumberInput(attrs={"class": "form-control", "style": "max-width: 160px;"}),
        help_text="No upper limit — more leads = longer scan.",
    )
    def clean_keywords(self):
        raw = self.cleaned_data["keywords"]
        keywords = []
        for line in raw.strip().splitlines():
            kw = line.strip()
            if kw:
                keywords.append(kw)
        if not keywords:
            raise forms.ValidationError("Enter at least one keyword.")
        return keywords
