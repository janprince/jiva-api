from django import forms


class SignupNamesForm(forms.Form):
    """Extra sign-up fields. allauth adds them to its sign-up form; the adapter
    stores them on the new person. Names are required, as on drbaffourjan.com."""

    given_name = forms.CharField(max_length=150, min_length=2)
    family_name = forms.CharField(max_length=150, min_length=2)

    def signup(self, request, user):  # required by allauth; names are saved in the adapter
        pass
