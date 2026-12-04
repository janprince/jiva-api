from django import forms


class SignupNamesForm(forms.Form):
    """Extra sign-up fields. allauth adds them to its sign-up form; the adapter
    stores them on the new person."""

    given_name = forms.CharField(max_length=150, required=False)
    family_name = forms.CharField(max_length=150, required=False)

    def signup(self, request, user):  # required by allauth; names are saved in the adapter
        pass
